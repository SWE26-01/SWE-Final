# 기능서: Agent Cloud · 스마트홈 앱 · Agent Studio · API

지금 레포에서 **실제로 동작하는 기능**만 적었다. 기준일은 2026-11-29이다. 실행 방법은 [RUN.md](RUN.md), 설계 배경은 [plan.md](../plan.md),
저녁 시나리오의 이름·값·API는 [evening-scenario.md](evening-scenario.md)에 있다.

## 0. 한눈에

| 구분 | 시연 주소 (AWS + Vercel) | 로컬 (개발) | 무엇 |
|---|---|---|---|
| Agent Cloud 화면 | https://swe-agent-cloud.vercel.app | http://127.0.0.1:3000 | 에이전트 찾기·설치·공유, 내 에이전트, Studio, 저녁 시나리오 |
| 스마트홈 앱 | https://swe-phone-app.vercel.app/home | http://127.0.0.1:3001/home | 에이전트와의 대화(제안 수락), 공간·기기, 외부 연결 |
| Agent Hub API | `<CLOUD_URL>/hub` | :8400 (`/docs`) | 계정, 에이전트 등록·검색·공유, 연결(설치), 설정, 기기 주인, 대화함, 시나리오 |
| Agent Studio API | `<CLOUD_URL>/studio` | :8500 (`/docs`) | 말로 에이전트 만들기, 안전 검사, 승인 |
| Device Gateway | `<CLOUD_URL>/gateway` (`GET /devices`만) | :8100 | 가상 집의 기기 11개. 주인 에이전트만 명령할 수 있다 |
| Event Collector | `<CLOUD_URL>/collector` | :8200 | 에이전트 요청 기록과 흐름, 에이전트 Online 상태 |
| LG Home Agent | AWS `home` 서비스 (밖에서 닿지 않음) | 19040 | runner + `home-a2a` 플러그인. A2A v1.0 |
| 운동·식단·건강 에이전트 | AWS `partners` 서비스 (밖에서 닿지 않음) | 9101 · 9102 · 9103 | Python `a2a-sdk` 1.2.2. A2A v1.0 |
| 기존 A2A 에이전트 | AWS `ecosystem` 서비스 (밖에서 닿지 않음) | 8081 ~ 8085 | inference-gateway 오픈소스 이미지 그대로 |
| Studio 에이전트 | `<CLOUD_URL>/agents/<id>` (카드 GET, A2A POST만) | agents 컨테이너의 runner :18700 `/agents/<id>` (Compose 안에서만) | AWS는 runner cloud 모드(`runtime` 서비스) |

`<CLOUD_URL>`은 CloudFront 주소 https://d1b0evfqbd03o4.cloudfront.net 이다. 그 밖의 경로는 404다.

```
브라우저 ──(세션 쿠키)──> 화면 서버(Next.js, Vercel) ──> Hub · Studio  (사람의 세션으로)
                                                     └─> Collector · Gateway (읽기 전용 토큰으로, 로그인한 사람만)
                               (화면 서버 ──HTTPS──> CloudFront ──> ALB ──> ECS 서비스)
Studio ──승인──> Hub ──배포·연결──> runtime(runner cloud 모드) ──> Studio 에이전트 실행
에이전트 ──A2A──> 에이전트,  에이전트 ──기기 부탁──> LG Home Agent ──기기 명령──> Gateway ──주인 확인──> Hub
에이전트 ──알림·제안──> Hub 대화함 ──> 폰 앱 대화 탭 ──수락·거절──> Hub ──user.decision──> 에이전트
```

**큰 규칙 네 가지**
1. 기기마다 주인 에이전트는 하나다. 지금은 LG Home Agent가 11개 전부의 주인이고, Gateway가 매번 Hub에 주인을 확인한다.
2. 에이전트는 Hub에서 **연결(설치)** 해야 동작한다. 연결할 때 사람이 권한(`request:<기기>`, `context:<에이전트>.<필드>`)을 승인한다.
3. 원본 기록은 그 사람에게만 간다. 에이전트끼리는 결론 필드만 주고받는다.
4. 브라우저에는 서비스 토큰이 없다. 브라우저에 있는 것은 자기 로그인 세션(httpOnly 쿠키)뿐이다.

---

## 1. Agent Cloud 화면 (`/`)

화면 이름은 **Agent Cloud**다. Hub와 Studio가 한 플랫폼이고, Hub 화면의 "+" 버튼이 Studio로 간다. 뒤의 API는 지금도 서비스 이름
그대로 Agent Hub, Agent Studio라고 부른다.

상단 바는 다섯 탭(홈 / 둘러보기 / 내 에이전트 / Studio / 시나리오)과 스마트홈 앱 바로가기, 프로필 메뉴로 되어 있다.

### 1.1 기능 목록

| 화면 | 기능 | 설명 | 쓰는 API |
|---|---|---|---|
| 로그인 | 회원가입 | 아이디(영문 소문자·숫자·`_` 3~20자), 이름, 비밀번호(6자 이상). `HUB_SIGNUP_CODE`가 있으면 가입 코드도. 약관·이메일 확인 없음 | `POST /api/auth/signup` |
| | 로그인 / 로그아웃 | 세션은 7일. 로그인하지 않으면 모든 화면이 `/login`으로 보낸다. 시연은 체험 계정 `lg01`~`lg10` | `POST /api/auth/login`, `/logout` |
| 프로필 메뉴 | 내 정보 | 이름, @아이디, 내 에이전트·스마트홈 앱 링크, 로그아웃 | `GET /api/auth/me` |
| 홈 | 검색 | 검색어 또는 빠른 검색어(운동·식단·건강·수면·거실)를 넣으면 둘러보기로 간다 | |
| | 현황 | 연결된 에이전트 수, 공유된 에이전트 수, 집의 기기 수 | `GET hub/agents`, `gateway/devices` |
| | 인기 에이전트 | 공유된 에이전트 중 별이 많은 것 | `GET hub/agents?shared=true&sort=stars` |
| | 우리 집 에이전트 | 지금 연결된 에이전트와 Online 표시 | `GET hub/agents`, `collector/agents` |
| | 새 에이전트(+) | 오른쪽 아래 버튼. Studio로 간다 | |
| 둘러보기 | 검색 | 이름·설명·아이디·만든 사람으로 찾는다 | `GET hub/agents?q=` |
| | 필터 / 정렬 | 전체 · 공유된 에이전트 · 내가 만든 / 인기순 · 설치순 · 최신순 | `?shared=true`, `?mine=true`, `?sort=` |
| | 카드 · 별 | 이름, @만든 사람, 설명, 연결 여부, 설치 수, 별. 카드에서 바로 별을 주거나 취소한다 | `POST hub/agents/{id}/star` |
| | 개발자용 등록 | Agent Card URL로 외부 A2A v1.0 에이전트를 등록한다(모달). 처음엔 등록한 사람만 본다 | `POST hub/agents/discover` |
| 에이전트 시트 | 열기 | 어느 화면에서든 카드를 누르면 열린다. PC는 오른쪽 드로어, 폰은 바텀시트. 주소는 `?agent=<id>` | `GET hub/agents/{id}` |
| (개요 탭) | 기기 · 주고받는 상태 · 정보 | 부탁하는 기기와 지금 상태, 공유하는 정보와 읽는 정보, 종류·역할·만든 사람·설치 수·Agent Card 주소 | `gateway/devices` |
| | 공유하기 / 공유 중지 | 만든 사람에게만 보인다. 공유하면 모든 계정의 카탈로그에 올라간다 | `POST hub/agents/{id}/share` |
| | 루틴 지금 실행 | 루틴 에이전트를 정한 시각을 기다리지 않고 바로 실행한다 | `POST hub/agents/{id}/run` |
| (대화 탭) | 에이전트와 대화 | LG Home Agent, 연결된 Studio 에이전트, 클라우드 에이전트, 연결된 기존 A2A 에이전트와 말을 주고받는다. 사람·에이전트마다 대화가 이어지고, 내용은 Hub에 저장하거나 로그로 남기지 않는다 | `POST hub/agents/{id}/chat` |
| (연결 탭) | 권한 승인 · 우리 집에 연결(설치) | 기기 제어 요청·정보 읽기 권한을 하나씩 체크해서 승인하고 연결한다. 클라우드 에이전트는 Hub가 토큰을 직접 전달하고(화면에 안 보임), Studio 에이전트는 실행기가 바로 시작한다. 그 밖의 외부 에이전트는 토큰을 모달에 한 번만 보여 준다 | `POST hub/connections` |
| | 설치 설정 | 에이전트가 선언한 설정 칸(텍스트, 비밀 값, Google 계정 연결). 비밀 값은 다시 보여 주지 않고 "저장됨"만 | `POST hub/connections`, `POST hub/oauth/google/start` |
| | 연결 해제 | 확인 모달 후 해제한다. 권한이 바로 풀리고 Studio 에이전트는 멈춘다 | `DELETE hub/connections/{id}` |
| | 카드 새로 읽기 / 삭제 | 삭제는 만든 사람만, 확인 모달 후. 기본 에이전트(LG Home Agent)는 삭제할 수 없다 | `POST …/refresh`, `DELETE hub/agents/{id}` |
| (설정 탭) | 설정 바꾸기 | 연결 뒤 설정 값을 바꾸거나 지운다(Google 설정을 지우면 계정 연결 해제) | `PUT hub/connections/{id}/settings` |
| (활동 탭) | 최근 요청 · Hub 기록 | 누가 누구에게 무엇을 요청했고 허용·거절과 사유, 등록·연결·해제·공유 기록 | `GET hub/agents/{id}/activity` |
| 내 에이전트 | 집에서 동작 중 · 내가 만든 에이전트 | 연결된 에이전트의 Online·기기 상태·권한 수, 내가 만든 에이전트의 공유 여부·별·설치 수 | `hub/agents`, `collector/agents`, `gateway/devices` |
| 시나리오 | 저녁 협업 (`/scenario`) | 시계(오늘 저녁 / 다음 날), "다음 장면" · "전체 재생" · "처음으로". "시작하기 전에"에서 운동·식단·건강 에이전트의 연결·준비와 LG Home Agent 응답을 확인한다. 장면 목록, 장면별 흐름 지도(에이전트·사람 사이 메시지와 거절), 집 기기 상태, 대화 기록. 제안을 기다리면 "폰에서 수락을 기다려요"와 "폰 화면 열기" | `GET/POST hub/scenarios/evening[/next\|play\|reset]`, `GET hub/inbox?run=`, `GET collector/flows/{id}`, `gateway/devices` |
| 공통 | 토스트 · 확인 모달 | 결과를 화면 아래에 잠깐 보여 준다. 해제·삭제·Studio 승인 전에 한 번 더 묻는다 | |

### 1.2 누가 무엇을 볼 수 있나

| 에이전트 | 만든 사람 | 다른 계정 |
|---|---|---|
| 기본 에이전트(LG Home Agent) | — | 항상 보임 |
| 내가 만들었거나 등록했고 공유 안 함 | 보임 · 공유/삭제 가능 | 안 보임. 단, 집에 연결되어 동작 중이면 보임 |
| 공유함 (`scripts/demo_seed.sh`가 공유하는 기존 A2A 에이전트 포함) | 보임 · 공유 중지/삭제 가능 | 보임 · 별 · 설치(연결) 가능 |

계정은 여럿이지만 **집은 하나**다. 다른 계정이 설치한 에이전트도 같은 가상 집의 기기를 부탁하고, 제안은 먼저 수락·거절한 사람의 것이다.

---

## 2. 스마트홈 앱 (`web/apps/home`, basePath `/home`)

폰에서는 화면 전체, PC에서는 가운데 한 열로 보인다. 아래 메뉴는 홈 / 대화 / Agent Cloud / 내 정보다. 데이터는 몇 초마다 새로 받는다.

| 화면 | 기능 | 설명 | 쓰는 API |
|---|---|---|---|
| 대화 | 에이전트의 알림과 제안 | 에이전트별 색으로 메시지가 쌓인다. 제안에는 단계 목록과 **수락 / 거절** 버튼이 있고, 결정 뒤에는 결과(수락함·거절함·만료됨)가 남는다. 새 메시지는 점과 토스트로 알린다. `?screen=chat&follow=1`은 대화를 열고 새 제안을 따라간다 | `GET hub/inbox`, `POST hub/inbox/{id}/accept\|decline` |
| 홈 헤더 | 요약 · 알림 종 | "에이전트 N개 연결 · 기기 M개 중 K개 켜짐". 새 요청이 있으면 종에 점이 뜨고, 누르면 활동 화면이 열린다 | `GET collector/flows` |
| 공간 탭 | 공간 목록 · 상세 | 거실·침실, 각 공간의 기기 수와 켜진 수. 상세에는 기기(상태, 주인)와 그 공간에서 일하는 에이전트 | `GET hub/spaces`, `gateway/devices` |
| | 외부 에이전트 연결 카드 | 검색창, 운동·식단·건강 에이전트 버튼(연결됐으면 대화, 아니면 연결), 더보기 | |
| 기기 탭 · 기기 시트 | 기기 목록 · 주인 | 공간별 기기와 상태. 기기를 누르면 지금 주인(LG Home Agent)과 이 기기를 부탁할 수 있는 에이전트 | |
| 외부 연결 탭 | 검색 · 사용 중 / 추가할 수 있어요 | Hub 검색과 같다. 연결된 에이전트(대화), 연결 안 된 에이전트(연결). 운동·식단·건강이 먼저 보인다 | `GET hub/agents?q=` |
| 에이전트 시트 | 대화·연결·설정·공유·별 | Agent Cloud의 시트를 그대로 쓴다. 클라우드 에이전트와의 대화에서 "내 혈당 기록 보여줘" 같은 말로 자기 기록을 읽고 쓴다 | Hub와 같음 |
| 활동 | 요청 기록 | 에이전트가 기기와 서로에게 보낸 요청과 허용·거절 | `GET collector/flows` |
| 내 정보 | 프로필 | 이름, @아이디, 만든 에이전트 수·공유 수·받은 별, 내가 만든 에이전트, 로그아웃 | `GET /api/auth/me` |

**앱에서 안 되는 것:** 기기를 직접 켜고 끌 수 없다. 기기는 주인 에이전트만 움직인다. LG Home Agent에게 대화로 부탁할 수는 있다.

Vercel에서는 두 앱의 도메인이 달라서 로그인도 앱마다 따로다(로컬 127.0.0.1에서는 쿠키를 같이 쓴다).

---

## 3. Agent Studio (Agent Cloud의 Studio 탭, "+")

| 단계 | 기능 | 설명 | 쓰는 API |
|---|---|---|---|
| 1. 쓰기 | 요청 입력 | 평범한 말로 500자까지 쓴다. ⌘/Ctrl+Enter로 만든다 | `POST studio/drafts` |
| | 공간 선택 | 자동 / 거실 / 침실. 고른 공간은 LLM이 바꿀 수 없다 | `GET hub/spaces` |
| | 예시 | 예시 문장을 눌러서 채운다 | |
| 2. 만들기 | 진행 표시 | 입력 안전 검사 → LLM 양식 채우기 → 규칙·지침 만들기 → 도구 잠금 검사 | |
| 2-1. 종류 결정 | 루틴 / 대화형 | "밤 10시 반에 침실 조명 꺼 줘"처럼 시각과 켜기·끄기 기기가 있으면 **루틴 에이전트**(기기를 갖지 않고 정한 시각에 LG Home Agent에게 부탁, `request:<기기>` 권한만). 그 밖의 요청(운동 코치, 식단 돌아보기 …)은 **대화형 에이전트**(LLM이 쓴 한 줄 지침, 기기·권한 없음). 비서가 쓸 데이터는 LLM이 정해진 목록(`calendar.read` 일정 보기, `calendar.write` 일정 만들기, `gmail.read` Gmail 읽기)에서만 고르고, 코드가 그만큼의 범위를 요청하는 Google 로그인 설정과 도구를 붙인다(`google_calendar_events`, 사람이 좋다고 한 뒤에만 쓰는 `google_calendar_create_event`, `gmail_messages`·`gmail_read`). 연결할 수 없는 외부 서비스(Outlook, Slack, 카카오톡, Notion, 웹 검색, 뉴스 …)가 필요한 요청은 LLM이 빠진 것의 이름을 말하는 `unsupported`이고, 읽는 척하는 비서는 만들지 않는다. 기기를 맡는 에이전트는 만들지 않는다("기기는 LG Home Agent가 맡아요") | |
| 3. 결과 | 막힘 (`blocked`) | `rm -rf`, `sudo`, 프롬프트 인젝션 같은 위험한 내용은 LLM에 보내지 않는다 | |
| | 질문 (`clarify`) | Studio(LLM)가 묻고, 사람이 답하면 LLM이 원래 요청과 그 질문으로 다시 판단한다. 메일 서비스를 말하지 않은 메일 요청이면 "어떤 메일을 확인할까요?" 같은 질문과 LLM이 쓴 `options`(예: Gmail, Outlook, 네이버 메일)를 준다: Gmail만 연결되고 다른 답은 `unsupported` | `POST studio/drafts/{id}/answer` |
| | 지원 안 함 / 실패 | 명령 실행, 파일, 결제·구매, 다른 집 제어, 기기 소유, 해로운 일은 거절한다(`unsupported`). 만들다 실패하면 `invalid`·`failed` | |
| | 승인 대기 (`ready`) | 요약(대화형이면 지침 줄마다, 하는 일·못 하는 일·가진 도구), 연결할 때 요청할 권한, 필요한 로그인(`needs`: Google 로그인과 읽기 전용 범위, 이유), 에이전트 정의(안전 검사 통과) | |
| 4. 승인 | 승인하고 등록 | 확인 모달 후 등록한다. Hub가 AWS 실행기(`runtime`)에 바로 배포해서 공개 링크 `<CLOUD_URL>/agents/<id>`, Agent Card 주소, A2A 주소가 나온다. 등록된 에이전트는 **만든 사람만** 본다 | `POST studio/drafts/{id}/approve` |
| 5. 추가 | Hub에서 보기·추가 | 에이전트 시트의 연결 탭으로 간다. 연결하면 바로 일한다 | Hub 연결 |
| 6. 대화 | 대화 탭 | 대화형 에이전트와 이야기한다 | `POST hub/agents/{id}/chat` |
| | 최근 초안 | 내 초안만 보인다(상태 색 표시) | `GET studio/drafts` |

**안전장치:**
- LLM은 정해진 목록에서 빈칸만 채운다. 기기 id, 권한, 설정, 도구, 경로는 코드(`studio/compile.py`)가 만든다.
- 대화형 에이전트의 지침은 한 줄씩 최대 10줄이다. 줄마다 위험 명령·프롬프트 인젝션·마크업 검사를 거친다.
- 만든 에이전트(`agent.json` + `AGENTS.md`)는 도구 잠금 검사(`harness.check_agent`)를 통과해야 등록된다. 도구는 캘린더 읽기 도구뿐이고
  셸·파일·웹 도구는 없다. 설정은 정해진 목록에서만 온다.
- LLM은 OpenRouter의 Claude Haiku(`anthropic/claude-haiku-5.5`)다.

---

## 4. API 기능서

### 4.0 인증 (누가 부르나)

| 호출자 | 토큰 | 할 수 있는 것 |
|---|---|---|
| 사람(계정) | Hub가 발급한 세션 토큰(7일, Hub에는 해시만 저장) | 보이는 에이전트 검색·연결·해제·대화, 내 것 공유·삭제, 별, Studio 초안, 대화함 수락·거절, 시나리오 진행 |
| 집 관리자 | `HOME_USER_TOKEN` (스크립트·테스트용, `scripts/demo_seed.sh`) | 사람과 같은 일을 모든 에이전트·초안에 대해 |
| 대시보드 | `DASHBOARD_TOKEN` | Gateway·Collector 읽기만 |
| Studio 서비스 | `STUDIO_TOKEN` | Hub에 에이전트 등록만 |
| runtime 서비스 | `RUNTIME_TOKEN` | Hub 토큰 확인·주인 조회, 실행기 제어 API, Studio의 `GET /drafts/{id}/files`. 등록은 못 함 |
| 시나리오 실행기 | `SCENARIO_TOKEN` | 클라우드 에이전트의 `/sim/reset`, `/sim/scene`만 |
| LG Home Agent | `AGENT_TOKEN_ROOT` (`.env`) | 자기 기기 명령, 이벤트 보고, A2A 요청 |
| 그 밖의 에이전트 | Hub가 발급한 토큰(연결마다) | 승인된 기기 부탁, 이벤트 보고, 대화함에 올리기, A2A 요청 |
| Hub(사람 대신) | `hub_key` = `HMAC-SHA256(HUB_SECRET, connection_id)` | 클라우드 에이전트에 `user.decision`, `records.*`, 대화 보내기 |

모든 요청은 `Authorization: Bearer <token>`을 쓴다. 오류는 `{"detail": {"reason_code", "message"}}` 형태다.
CloudFront를 거친 요청(`x-swe-edge: 1`)은 각 서비스의 공개 경로만 닿는다(`services/common/edge.py`, `/docs`·`/audit`는 404).

### 4.1 화면 서버 (Next.js, Vercel 또는 :3000/:3001)

| 메서드 | 경로 | 설명 |
|---|---|---|
| POST | `/api/auth/signup` · `/api/auth/login` | Hub에서 세션을 받아 httpOnly 쿠키(`ah_session`)에 넣는다. 토큰은 페이지에 돌려주지 않는다 |
| POST | `/api/auth/logout` | Hub 세션을 지우고 쿠키를 비운다 |
| GET | `/api/auth/me` | 지금 로그인한 사람. 없으면 401 `LOGIN_REQUIRED` |
| GET | `/api/oauth/google/callback` | Agent Cloud만. Google이 돌아오는 곳. `{code, state}`를 Hub `POST /oauth/google/callback`으로 서버끼리 넘긴다 |
| * | `/api/{hub\|studio\|collector\|gateway}/…` | 서버 쪽 프록시. 허용 목록(`web/packages/core/src/proxy.ts`)에 있는 요청만 통과하고, 나머지는 404 `NOT_ALLOWED` |

**프록시가 통과시키는 요청**
- **hub**
  - GET: `agents`, `agents/{id}`, `agents/{id}/activity`, `spaces`, `connections`, `scenarios/evening`, `inbox`
  - POST: `connections`, `agents/discover`, `agents/{id}/refresh|share|star|chat|run`, `scenarios/evening/next|play|reset`,
    `inbox/{id}/accept|decline`, `oauth/google/start`
  - PUT: `connections/{id}/settings`
  - DELETE: `connections/{id}`, `agents/{id}`
- **studio**
  - GET: `drafts`, `drafts/{id}`
  - POST: `drafts`, `drafts/{id}/answer|approve`
- **collector:** GET `agents`, `flows`, `flows/{id}`
- **gateway:** GET `devices`

기기 명령, `tokens/verify`, 에이전트 등록, 대화함에 올리기(`POST /inbox`)는 화면에서 부를 수 없다.

### 4.2 Agent Hub (:8400, `<CLOUD_URL>/hub`)

| 메서드 | 경로 | 누가 | 설명 |
|---|---|---|---|
| POST | `/auth/signup` | 누구나 | `{username, name, password, code?}` → 계정 생성 + 세션 `{user, token, expires_at}`. `HUB_SIGNUP_CODE`가 있으면 `code`가 맞아야 한다 |
| POST | `/auth/login` | 누구나 | `{username, password}` → 세션. 틀리면 401 `BAD_LOGIN` |
| POST | `/auth/logout` | 세션 | 그 세션 삭제 |
| GET | `/auth/me` | 토큰·세션 | `{id, name, role, member}` (Studio가 세션 확인에 쓴다) |
| GET | `/agents` | 토큰·세션 | 검색. `q`, `shared`, `mine`, `sort=created\|stars\|installs\|new`, `skill`, `space`, `role`, `origin`, `connected`. 계정에는 보이는 것만 |
| GET | `/agents/{id}` | 토큰·세션 | 에이전트 하나(만든 사람, 공유 여부, 별, 설치 수, 연결 여부, `settings_schema`, `settings_status`) |
| POST | `/agents` | Studio | Studio가 만든 에이전트 등록(`created_by`, 파일 포함). Hub가 실행기에 배포한다(`POST /deploy`) |
| POST | `/agents/discover` | 사람 | `{card_url, id?}` → Agent Card를 읽고 외부 에이전트로 등록. 카드의 `request:`·`context:` 태그가 권한 목록이 된다(모르는 기기는 422 `INVALID_CARD`). `HUB_DISCOVER_HOSTS`가 있으면 그 호스트만 |
| POST | `/agents/{id}/refresh` | 사람 | Agent Card를 다시 읽는다 |
| POST | `/agents/{id}/share` | 만든 사람 | `{shared}` 카탈로그 공유 / 공유 중지 |
| POST | `/agents/{id}/star` | 계정 | `{starred}` 별 / 취소 |
| POST | `/agents/{id}/run` | 사람 | 루틴 에이전트를 지금 실행 → `{request_id, results}` (루틴이 아니면 `NOT_A_ROUTINE`) |
| POST | `/agents/{id}/chat` | 사람 | `{message}` → `{reply}`. LG Home Agent는 집 실행기(`HUB_HOME_RUNNER_URL`), Studio 에이전트는 실행기, 외부 에이전트는 카드의 A2A 주소로 TextPart `SendMessage`(사람마다 `contextId` 이어 씀, `TASK_STATE_WORKING`이면 최대 90초 `GetTask`). 클라우드 에이전트에는 `Bearer <hub_key>`. 내용은 저장·로그하지 않는다. 409 `NOT_CONNECTED`, 502 `AGENT_UNREACHABLE` |
| DELETE | `/agents/{id}` | 만든 사람 | 삭제(연결도 끊고 실행기에서도 지운다). 기본 에이전트는 400 `PLATFORM_AGENT` |
| GET | `/connections` | 토큰·세션 | 연결 목록(`agent_id`, `active`로 거른다) |
| POST | `/connections` | 사람 | `{agent_id, permissions?, settings?}` 설치. 카드 호스트가 `HUB_PARTNER_HOSTS`에 있으면 토큰을 에이전트에 직접 전달(`token: null, launch: "handed_over"`), Studio 에이전트는 실행기에 `POST /launch`, 그 밖에는 새 토큰을 한 번만 준다 |
| PUT | `/connections/{id}/settings` | 연결한 사람 | `{"settings": {name: 값 \| null}}`. 비밀 값은 `HUB_SECRET`에서 만든 키로 암호화, 응답은 `settings_status`만 |
| DELETE | `/connections/{id}` | 사람 | 해제. 토큰·권한이 바로 풀리고, 클라우드 에이전트에는 `DELETE <base>/hub/connection`, Studio 에이전트는 `DELETE /launch/<id>` |
| POST | `/oauth/google/start` | 사람 | `{connection_id}` 또는 `{agent_id}` → `{url}` (Google 로그인 주소). 설정 안 됐으면 503 `GOOGLE_NOT_CONFIGURED` |
| POST | `/oauth/google/callback` | 화면 서버 | `{code, state}` → `{agent_id, connection_id}`. refresh token은 Hub에 암호화해 저장 |
| GET | `/connections/{id}/oauth/google/token` | 그 에이전트(자기 Hub 토큰) | 짧은 access token `{access_token, expires_in}`. 캘린더 권한이 없으면 422 `GOOGLE_SCOPE_MISSING` |
| GET | `/inbox?run=&limit=50` | 사람 | `InboxItem[]`(오래된 것부터): 에이전트의 알림과 제안 |
| POST | `/inbox` | 에이전트(Hub 토큰) | 알림·제안 올리기 → 201. `text`는 400자 이하, 결론만 |
| POST | `/inbox/{id}/accept` · `/decline` | 사람 | 제안 결정 → 에이전트에 `user.decision`(Bearer `hub_key`). 409 `ALREADY_DECIDED`, 410 `PROPOSAL_EXPIRED`, 502 `AGENT_UNREACHABLE`(대기 상태 유지) |
| GET | `/scenarios/evening` | 사람·대시보드 | `ScenarioState`(실행 id, 상태, 시계, 장면별 상태·흐름·기기, 기다리는 제안, 에이전트 준비) |
| POST | `/scenarios/evening/next` · `/play` · `/reset` | 사람 | 바로 상태를 돌려주고 일은 백그라운드에서 한다. 409 `SCENARIO_BUSY`, `WAITING_FOR_USER`, `SCENARIO_DONE` |
| GET | `/spaces` | 토큰·세션 | 공간별 기기와 지금 주인 |
| GET | `/ownership` | 토큰·세션 | 기기 → 지금 주인 에이전트 |
| POST | `/tokens/verify` | 에이전트·서비스 | `{token}` → `{active, agent_id, connection_id, permissions}` |
| GET | `/runtime/peers` | 토큰 | 연결된 에이전트의 A2A 주소 |
| GET | `/runtime/acl/{id}` | 토큰 | 그 에이전트의 어떤 필드를 누가 읽어도 되는지 |
| GET | `/agents/{id}/activity` | 토큰·세션 | Hub 기록 + Collector의 요청 흐름 |
| GET | `/audit` | 토큰 | 전체 기록 (CloudFront로는 닿지 않음) |

**주요 오류 코드:**
- 연결·주인: `OWNERSHIP_CONFLICT`(409), `ALREADY_CONNECTED`, `ALREADY_REVOKED`, `NOT_REQUESTED`, `NOT_CONNECTED`
- 에이전트·기기: `UNKNOWN_AGENT`, `UNKNOWN_DEVICE`, `AGENT_EXISTS`, `INVALID_CARD`, `CARD_UNAVAILABLE`, `HOST_NOT_ALLOWED`, `PLATFORM_AGENT`, `AGENT_UNREACHABLE`
- 계정·권한: `NOT_CREATOR`, `ACCOUNT_ONLY`, `USERNAME_TAKEN`, `BAD_LOGIN`, `BAD_SIGNUP_CODE`
- 설정·Google: `REQUIRED_SETTING`, `UNKNOWN_SETTING`, `GOOGLE_NOT_CONFIGURED`, `GOOGLE_NOT_CONNECTED`, `GOOGLE_SCOPE_MISSING`
- 대화함·시나리오: `ALREADY_DECIDED`, `PROPOSAL_EXPIRED`, `SCENARIO_BUSY`, `WAITING_FOR_USER`, `SCENARIO_DONE`

### 4.3 Agent Studio (:8500, `<CLOUD_URL>/studio`)

| 메서드 | 경로 | 누가 | 설명 |
|---|---|---|---|
| POST | `/drafts` | 사람 | `{request, space?}` → 초안. 상태는 `blocked`, `clarify`, `unsupported`, `invalid`, `failed`, `ready` 중 하나. `options`(Studio 코드가 물은 질문의 답 목록, 아니면 null), `needs`(`[{kind: "login", provider: "google", service, scopes, why}]`) |
| GET | `/drafts` · `/drafts/{id}` | 사람·대시보드 | 내 초안(관리자 토큰은 전부). 남의 초안은 404 |
| POST | `/drafts/{id}/answer` | 사람 | `{answer}` 질문에 답하고 다시 만든다 |
| POST | `/drafts/{id}/approve` | 사람 | Hub에 `RUNTIME_PUBLIC_BASE_URL/agents/<id>`로 파일과 함께 등록 → `registered`, 응답에 `link`, `card_url`, `a2a_url` |
| GET | `/drafts/{id}/files` | runtime 토큰 | 승인된 에이전트의 파일(실행기가 잃었을 때 Hub가 다시 받는다) |
| POST | `/harness/check` | 사람·대시보드 | `{text}` 입력 차단 규칙에 걸리는지 확인 |
| GET | `/templates` | 사람·대시보드 | 템플릿 목록 |

**오류 코드:** `EMPTY`, `UNKNOWN_SPACE`, `UNKNOWN_DRAFT`, `NOT_ASKING`, `NOT_READY`, `HARNESS`, `HUB`

### 4.4 Device Gateway (:8100, `<CLOUD_URL>/gateway`는 `GET /devices`만)

| 메서드 | 경로 | 누가 | 설명 |
|---|---|---|---|
| GET | `/devices` | 에이전트·대시보드 | 모든 기기(이름, 공간, 주인, 상태, 마지막 변경 시각) |
| GET | `/api/states/{entity_id}` | 에이전트·대시보드 | 기기 하나(Home Assistant REST 형태) |
| POST | `/api/services/{domain}/{service}` | 주인 에이전트 | 기기 명령. 허용 서비스는 `input_boolean.turn_on\|turn_off\|toggle`, `input_select.select_option`, `input_number.set_value`. 주인이 아니면 403, Hub에 닿지 않으면 503(명령 거절) |
| WS | `/ws?token=` | 대시보드 | 기기 상태 실시간 |

### 4.5 Event Collector (:8200, `<CLOUD_URL>/collector`)

| 메서드 | 경로 | 누가 | 설명 |
|---|---|---|---|
| POST | `/events` | 에이전트 | 이벤트 한 줄 보고(정해진 필드만 저장하고, 문장·값은 남기지 않는다). 사람과 주고받은 일은 `to`/`from`이 `"user"` |
| GET | `/events` | 대시보드 | 이벤트 목록 |
| GET | `/flows?prefix=<run>-` · `/flows/{flow}` | 대시보드 | 요청 하나를 여러 에이전트에 걸쳐 묶은 흐름(요청자, 동작, 허용·거절, 사유). `prefix`로 시나리오 한 실행만 |
| GET | `/agents` | 대시보드 | 에이전트별 Online과 마지막 활동 |
| WS | `/ws?token=` | 대시보드 | 이벤트 실시간 |

### 4.6 실행기 runner (`agents/runner`, 제어 API :18700, 밖에서 닿지 않음)

집(`RUNNER_MODE=home`, AWS `home` 서비스)은 LG Home Agent를 19040에서 돌리고, 클라우드(`RUNNER_MODE=cloud`, AWS `runtime` 서비스)는
Studio 에이전트만 경로 기반으로 돌린다. 제어 API는 Bearer `RUNTIME_TOKEN`이다.

| 메서드 | 경로 | 누가 | 설명 |
|---|---|---|---|
| POST | `/deploy` | Hub | `{id, files}` Studio가 승인한 에이전트의 파일을 쓰고 카드를 바로 연다(아직 일하지 않음) |
| DELETE | `/deploy/{id}` | Hub | 멈추고 파일·토큰·설정을 지운다 |
| POST | `/launch` | Hub | `{id, token, settings?, connection_id?, files?}` 연결: 토큰과 설정을 받아 시작한다 |
| DELETE | `/launch/{id}` | Hub | 해제: 일을 멈추고 토큰·설정을 잊는다(카드는 남음) |
| PUT | `/agents/{id}/settings` | Hub | 바뀐 설정 값 |
| GET | `/launch` | Hub | 지금 일하는 Studio 에이전트 |
| POST | `/chat` | Hub | 사람의 대화 한 턴 |
| POST | `/run/{id}` | Hub | 루틴을 지금 실행: LG Home Agent에 `device.control`을 보내고 Collector에 기록 |
| GET | `/agents/{id}/.well-known/agent-card.json` | 누구나 | Studio 에이전트의 카드 (`<CLOUD_URL>/agents/<id>/…`) |
| POST | `/agents/{id}/a2a/v1` | 연결된 에이전트(Hub 토큰) 또는 runtime 토큰 | Studio 에이전트에 A2A v1.0 `SendMessage`(TextPart) |
| GET | `/health` | 누구나 | `{ok, agents, deployed}` |

### 4.7 에이전트끼리 (A2A v1.0)

- **Agent Card:** `GET <base>/.well-known/agent-card.json`. 표준 카드이고, 역할·소유 기기·공개 필드·요청할 기기·읽는 필드·기록 스킬은
  `skills[].tags`(`home|external`, `device:`, `field:`, `request:`, `context:`, `records:read|write`, `setting:`)로 나타낸다.
  LG Home Agent의 `<base>`는 `http://host:19040/plugins/a2a`, 클라우드 에이전트는 `http://host:<port>`다.
- **요청:** `SendMessage`, 헤더 `A2A-Version: 1.0`. 메시지는 DataPart 하나이고 `data.type`은 아래 중 하나다. 자세한 필드는
  [spec/home-a2a.md](../spec/home-a2a.md)에 있다. LG Home Agent는 Task를 저장하지 않는다(`GetTask`는 항상 -32004). 제안하는
  클라우드 에이전트만 Task를 저장한다.

| type | 방향 | 하는 일 |
|---|---|---|
| `context.subscribe` / `unsubscribe` | 에이전트 → 필드를 가진 에이전트 | 공개된 필드 구독(허용된 필드만) |
| `context.query` | 에이전트 → 필드를 가진 에이전트 | 공개된 필드 한 번 조회 |
| `context.update` | 필드를 가진 에이전트 → 구독자 | 값이 바뀌면 알림 |
| `device.control` | 에이전트 → LG Home Agent | 기기 제어 부탁. 승인된 `request:<기기>`만, 값 검사 후 정책이 거절할 수 있다(`SAFETY_POLICY`) |
| `user.decision` | Hub → 제안한 에이전트 | 사람의 수락·거절로 `TASK_STATE_INPUT_REQUIRED` Task를 이어 간다 |
| `records.read` / `records.write` | Hub(사람 대신, `hub_key`) → 기록을 가진 에이전트 | 그 사람의 원본 기록 읽기·쓰기. 다른 에이전트는 `FIELD_NOT_ALLOWED` |

- **LG Home Agent의 LLM 도구:** `a2a_status`, `a2a_control` (다른 에이전트의 요청은 LLM 없이 코드가 처리한다)
- **결과 코드:** `OK`, `PARTIAL`, `UNAUTHORIZED`, `FIELD_NOT_ALLOWED`, `STALE`, `NOT_OWNER`, `SAFETY_POLICY`, `PEER_UNREACHABLE`,
  `UNKNOWN_PEER`, `EXECUTION_FAILED`, `BAD_REQUEST`, `DECLINED`, `EXPIRED`

### 4.8 클라우드 에이전트 (`partners/`, 각자의 `<base>`)

| 메서드 | 경로 | 인증 | 설명 |
|---|---|---|---|
| GET | `/.well-known/agent-card.json` | 없음 | 카드. `name`은 id, 스킬 `<agent>.records.read`·`records.write` 포함 |
| POST | `/a2a/v1` | Bearer: 다른 에이전트의 Hub 토큰 또는 이 에이전트의 `hub_key` | A2A JSON-RPC. `hub_key`만 `user.decision`, `records.*`, 대화(TextPart)를 보낼 수 있다 |
| POST / DELETE | `/hub/connection` | 본문의 토큰을 Hub로 확인 / Bearer `hub_key` | 토큰 전달·회수 |
| POST | `/sim/reset` · `/sim/scene` | Bearer `SCENARIO_TOKEN` | 시나리오 처음으로 / 그 장면을 이끄는 에이전트만 일을 시작 |
| GET | `/health` | 없음 | `{ok, ready, agent}` (`ready` = Hub 토큰이 있는가) |

자세한 장면별 흐름과 기록 형식은 [partners/README.md](../partners/README.md).

---

## 5. 아직 안 되는 것

| 항목 | 상태 |
|---|---|
| 방 에이전트, 집 가상화 | 향후 계획. 지금은 LG Home Agent 하나가 기기 11개를 맡는다 |
| 집(가구)별 분리 | 계정은 여럿이지만 집과 기기는 하나를 같이 쓴다 |
| 앱에서 기기 직접 제어 | 설계상 없다. 주인 에이전트만 명령한다 |
| Studio로 고치기 | 없다. 새로 만들고 이전 것을 지운다 |
| 기기를 맡는 Studio 에이전트 | 만들지 않는다. 기기는 LG Home Agent가 맡고 Studio 에이전트는 부탁만 한다 |
| 클라우드 에이전트의 실제 데이터 | 가상 인물 한 명의 기록 파일(`partners/data/<agent>/`)이다. 시나리오 중 쓴 기록은 `/sim/reset`이 처음 파일로 되돌린다 |
| 긴 대화 | CloudFront 오리진 타임아웃이 기본 60초라 그보다 긴 대화는 504 |
| LG Home Agent의 토큰 | `.env`(`AGENT_TOKEN_ROOT`)에 고정되어 있다(나머지는 Hub가 발급) |
| 가상 기기 상태 | Gateway 메모리에만 있어서, AWS `home` 서비스(로컬 `gateway`)가 재시작하면 처음 상태로 돌아간다 |
| 클라우드 에이전트의 Hub 토큰 | 메모리에만 있어서, 재시작하면 다시 연결해야 한다(`scripts/demo_seed.sh`) |

---

## 6. 기획(plan.md) 대비 점검

| 기획 | 지금 | 판단 |
|---|---|---|
| LG Home Agent가 기기 전부의 주인, 다른 에이전트는 부탁만 (3.1) | 구현. 거실 7개·침실 4개, Gateway가 주인을 다시 확인 | ✅ |
| 정책은 누가 요청하든 (3.1) | 수면 모드 중 거실 안내 방송·음악 거절(`SAFETY_POLICY`), 사람·에이전트·LG Home Agent 모두 | ✅ |
| 클라우드 에이전트, 결론만 공유, 원본은 그 사람에게만 (3.2) | 운동·식단·건강(Python `a2a-sdk`), `records.*`는 `hub_key`만, 나머지 `FIELD_NOT_ALLOWED` | ✅ |
| 기존 A2A 에이전트 (3.2) | inference-gateway 이미지 그대로, 카탈로그 공유·설치·대화 | ✅ |
| 사람이 제안을 수락 (3.2, 4장) | 폰 앱 대화 탭, `user.proposal`·`user.decision` | ✅ |
| Studio로 만들기·지우기 / 고치기 (3.3) | 루틴·대화형 만들기, Hub에서 삭제 / 고치기 없음 | ✅ / ❌ |
| Running Agents: 클라우드 배포, 공개 주소 (3.3) | AWS `runtime`, `<CLOUD_URL>/agents/<id>`, "추가"로 설치 | ✅ |
| Hub Registry · Share & Install (3.3) | 계정, 카탈로그, 공유, 별, 설치, 설치 설정·Google 로그인 | ✅ (집은 하나) |
| 저녁 협업 시나리오 (4장) | Hub 시나리오 실행기 + Agent Cloud `/scenario` + 폰 대화 | ✅ |
| 에이전트별 SLM | Claude Haiku 호출로 대체하기로 결정 | ✅ (결정됨) |
| Registry(RDS)·클라우드 배포 (5.1) | AWS ECS·RDS·CloudFront, 화면은 Vercel | ✅ |
| 방 에이전트 (향후 계획) | 없음 | — |
| 검증 항목 (5.3) | `scripts/scenario.sh --evening`, `verify_integration.py`, `test_hub_studio.sh`, `infra/aws/smoke.sh`, 단위 테스트(partners `test_privacy`·`test_records`·`test_proposal`, runner `evening.test.ts`) | ✅ |
