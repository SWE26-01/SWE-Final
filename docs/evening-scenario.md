# 저녁 협업 시나리오: 구현 기준

최종 기획(2026-11-29)의 대표 시나리오 "운동·식단·건강 에이전트의 저녁 협업"을 이 레포에서 어떻게 돌리는지 정한 문서다.
에이전트 메시지 규칙은 [spec/home-a2a.md](../spec/home-a2a.md), 이 문서는 그 위의 이름·값·HTTP API를 정한다.
값을 바꿀 때는 이 문서를 먼저 고친다.

**실행 위치(2026-11-30):** 로컬 노트북에서는 아무것도 띄우지 않는다. 백엔드 전부(LG Home Agent와 가상 집(Device Gateway)을
포함)는 AWS ECS, 화면 두 개(Agent Cloud, 폰 앱)는 Vercel이다. 로컬 `docker compose`는 개발용으로만 남는다.

시나리오는 가상의 예시다. 제2형 당뇨로 식단과 운동을 관리하는 직장인이 19:10에 라면과 김밥으로 늦은 저녁을 먹는다.
오늘 운동 계획은 하체 근력 40분이다. 어느 에이전트도 전체 상황을 혼자 알지 못한다.

## 1. 에이전트

| id | 이름(화면) | 어디서 | 포트 | 가진 데이터(원본은 밖으로 안 나감) |
|---|---|---|---|---|
| `root` | LG Home Agent | AWS `home` 서비스(runner, 가상 집과 함께) | 19040 | 집 기기 11개의 주인 |
| `workout` | 운동 에이전트 | 클라우드(partners) | 9101 | 인바디, 운동 기록, 오늘 계획 |
| `diet` | 식단 에이전트 | 클라우드(partners) | 9102 | 식사 기록 |
| `health` | 건강 에이전트 | 클라우드(partners) | 9103 | 심박, 수면, 스트레스, 혈당 |

클라우드 에이전트 3개는 Python `a2a-sdk` 1.2.2로 만든다(집의 TypeScript 에이전트와 다른 프레임워크). 카드 `name`은 id와 같다.
가진 데이터는 가상의 사람 한 명의 기록 파일(`partners/data/<agent>/`의 CSV·JSON)이다. 사람은 Hub를 통해 자기 기록을 읽고 쓸 수 있고
(카드 스킬 `<agent>.records.read`·`<agent>.records.write`, spec 3절 `records.*`, 또는 "내 혈당 기록 보여줘" 같은 대화),
다른 에이전트에게는 결론 필드만 간다. 시나리오 중 쓴 기록은 `/sim/reset`이 처음 파일로 되돌린다.
사람이 대화로 조언을 물으면 각자 정해진 규칙으로 답한다(카드 스킬 `diet.recommend` 메뉴 추천, `workout.recommend` 운동 추천,
`health.summary` 건강 상태 요약; 예시 문장이 Hub 라우터의 근거다). 식단은 건강에게 `glucose_trend`를, 운동은 건강에게
`body_state`와 식단에게 `minutes_since_meal`을 그 자리에서 `context.query`로 묻고(3초, 못 받으면 앞서 받은 값), 건강은 자기 기록만
쓴다. 답 끝에는 "건강 에이전트에게 혈당 추세를 A2A로 물어보고 … 정리한 추천이에요"처럼 과정을 한 문장으로 말하고, 결과 DataPart의
`trace`(5.1 `TraceStep`)에 그 단계를 라벨로만 담는다. 조언은 LLM을 거치지 않고 그 사람에게만 간다(요청 id는 `chat-<hex>/advice`).

## 2. 집 기기 (모두 `root` 소유, `services/config/devices.yaml`)

| entity | 공간 | kind | 값 |
|---|---|---|---|
| `input_boolean.living_light` | living_room | light | on/off |
| `input_select.living_light_scene` | living_room | light_scene | `normal`, `bright`, `soft`, `indirect` |
| `input_boolean.living_tv` | living_room | tv | on/off |
| `input_select.living_tv_content` | living_room | tv_content | `none`, `walking`, `stretching`, `breathing` |
| `input_select.living_tv_speed` | living_room | playback_speed | `normal`, `slow`, `slower` |
| `input_select.living_music` | living_room | music | `silent`, `upbeat`, `moderate`, `calm` |
| `input_select.living_announcement` | living_room | announcement | `none`, `meal_warning`, `workout_start`, `bedtime`, `morning_tip` |
| `input_boolean.bedroom_light` | bedroom | light | on/off |
| `input_boolean.bedroom_ac` | bedroom | ac | on/off |
| `input_number.bedroom_ac_temperature` | bedroom | ac_temperature | 18~28, step 0.5, 처음 24 (°C) |
| `input_boolean.bedroom_sleep_mode` | bedroom | sleep_mode | on/off |

옵션 이름에는 `on`, `off`, `yes`, `no`를 쓰지 않는다(YAML이 불리언으로 읽는다).

**LG Home Agent 정책:** `input_boolean.bedroom_sleep_mode`가 켜져 있으면 `input_select.living_announcement`를 `none` 이외의 값으로,
`input_select.living_music`을 `silent` 이외의 값으로 바꾸는 SET을 `SAFETY_POLICY`로 거절한다
("침실이 수면 모드라 거실 안내 방송과 음악은 바꿀 수 없어요").

## 3. 공개 필드와 권한

필드 값은 결론 라벨이나 작은 정수만이다.

| 에이전트 | 공개 필드(`field:`) | 읽는 필드(`context:`) | 요청할 기기(`request:`) |
|---|---|---|---|
| `diet` | `meal_balance`(`carb_heavy`\|`balanced`\|`protein_rich`), `minutes_since_meal`(정수) | `health.glucose_trend` | `living_announcement` |
| `health` | `glucose_trend`(`rising_fast`\|`stable`\|`falling`), `heart_rate_zone`(`below`\|`in_target`\|`above_target`), `body_state`(`ok`\|`caution`\|`rest`), `stress`(`normal`\|`high`) | `diet.meal_balance`, `workout.session_state` | `living_tv_content`, `living_light_scene`, `living_music`, `bedroom_light`, `bedroom_ac`, `bedroom_ac_temperature`, `bedroom_sleep_mode` |
| `workout` | `plan_today`(`strength_40`\|`walk20_stretch10`), `session_state`(`idle`\|`walking`\|`stretching`\|`done`) | `health.body_state`, `health.heart_rate_zone`, `diet.minutes_since_meal` | `living_tv`, `living_tv_content`, `living_tv_speed`, `living_light`, `living_light_scene`, `living_music` |

(`request:` 값은 entity id 전체를 쓴다. 예: `request:input_select.living_announcement`.)

## 4. 타임라인

| 장면 id | 시각 | 이끄는 에이전트 | 무엇이 일어나나 | `root`에게 보내는 요청 | 폰 대화 |
|---|---|---|---|---|---|
| `meal` | 19:30 | diet | 식사 기록을 보고 `meal_balance=carb_heavy`, 건강·운동에 `context.update`. 건강이 `glucose_trend=rising_fast`로 답함 | announcement=`meal_warning` | 식단 알림 |
| `plan` | 19:35 | workout | 건강에 `body_state`(`caution`), 식단에 `minutes_since_meal`(25)을 묻고 계획을 `walk20_stretch10`으로 바꿈. 근력은 내일 07:00로 | — | 운동 **제안**(수락/거절), 수락을 기다림 |
| (수락) | 19:50 | workout | 제안 Task가 이어짐 | living_tv ON, tv_content=`walking`, living_light ON, light_scene=`bright`, music=`upbeat` | 결과 |
| `pace` | 20:00 | health | 심박이 목표보다 높음 → workout에 `heart_rate_zone=above_target` | (workout이) tv_speed=`slow`, music=`moderate` | 알림 |
| `stretch` | 20:10 | workout | 걷기 20분 끝, `session_state=stretching` | tv_content=`stretching`, light_scene=`soft` | — |
| `relax` | 21:30 | health | `stress=high` → 호흡 가이드 **제안** | (수락 후) light_scene=`indirect`, music=`calm`, tv_content=`breathing` | 건강 제안, 수락을 기다림 |
| `bedtime` | 22:30 | health | 취침 준비 | bedroom_light OFF, bedroom_ac ON, ac_temperature=26, bedroom_sleep_mode ON | 알림 |
| `morning` | 다음 날 07:00 | diet, workout | 식단: 단백질 위주 아침을 안내 방송으로 시도 → 수면 모드라 **`SAFETY_POLICY` 거절** → 대화 메시지로 보냄. 운동: 07:00 하체 근력 30분 | announcement=`morning_tip`(거절됨) | 메시지 2개 |

**요청 id:** 장면은 `<run>-<HHMM>[/<단계>]`, 수락으로 이어지는 일은 제안의 흐름을 이어서 `<run>-1935/accept`,
`<run>-2130/accept`, 초기화는 `<run>-reset/<agent>`다.

**reset:** 새 실행 id `ev<6자리 hex>`를 만든다. 각 에이전트가 자기가 바꾼 기기를 처음 값으로 되돌린다(workout: TV·조명 off,
`none`/`normal`/`silent`; diet: announcement `none`; health: 침실 조명 off, 에어컨 off, 24°C, 수면 모드 off, light_scene `normal`).

**협업 규칙:** 각자 자기 분야를 책임지고 모르는 건 가진 쪽에 묻는다. 몸 상태 경고가 운동 계획보다 우선한다. 추천을 받을지는
사람이 고른다. 원본 기록 대신 결론만 오간다. 치료 결정은 의료진이 한다. 판단은 정해진 규칙(매번 같은 결과)이고, 사람에게 보일
문장만 Claude Haiku(OpenRouter)가 결론 라벨로부터 만든다(실패하면 고정 문장).

## 5. HTTP API

### 5.1 Hub (사람과 화면) — 화면은 각 앱의 서버 프록시(`web/packages/core/src/proxy.ts`)로만 부른다

| 메서드 | 경로 | 누가 | 설명 |
|---|---|---|---|
| GET | `/scenarios/evening` | 사람 | `ScenarioState` |
| POST | `/scenarios/evening/next` \| `play` \| `reset` | 사람 | 바로 `ScenarioState`를 돌려주고 일은 백그라운드에서 한다. 409 `SCENARIO_BUSY`, 409 `WAITING_FOR_USER` |
| GET | `/inbox?run=&limit=50` | 사람 | `InboxItem[]`, 오래된 것부터 |
| POST | `/inbox/{id}/accept` \| `decline` | 사람 | `InboxItem`. 409 `ALREADY_DECIDED`, 410 `PROPOSAL_EXPIRED`, 502 `AGENT_UNREACHABLE`(대기 상태 유지) |
| POST | `/inbox` | 에이전트(Hub 토큰) | spec 5절의 메시지·제안 올리기 → 201 `InboxItem` |
| POST | `/agents/{id}/chat {message, agent_id?}` | 사람 | 연결된 에이전트와 대화 한 턴 → `ChatReply`. `id`가 `root`이면 Hub가 메시지마다 답할 에이전트를 고른다(아래). `agent_id`(`/route`가 알려 준 값)를 주면 그 사람이 볼 수 있는 에이전트일 때 다시 고르지 않는다 |
| POST | `/agents/root/route {message}` | 사람 | `RouteOut`: 이 메시지에 누가 답할지(채팅과 같은 판단). 연결·전송·기억은 하지 않는다. 화면은 이것을 먼저 불러 "식단 에이전트와 대화 중…"을 보여 주고 채팅을 부른다 |

```ts
type ScenarioState = {
  id: "evening"; run: string | null; status: "idle" | "running" | "waiting" | "done" | "failed";
  clock: string /* "19:35" */; day: 1 | 2; speed: number; updated_at: string; current: string | null /* 장면 id */;
  waiting: { inbox_id: string; agent: string; title: string } | null;
  agents: { id: string; connected: boolean; ready: boolean }[];   // workout, diet, health
  scenes: { id: string; at: string; day: 1 | 2; title: string; summary: string;
            status: "pending" | "running" | "waiting" | "done" | "failed";
            flows: string[] /* Collector flow id */; agents: string[]; devices: string[] /* entity id */ }[];
}
type InboxItem = {
  id: string; ts: string; run: string | null; clock: string | null; from: string /* agent id */; text: string;
  request_id: string | null;
  proposal?: { proposal_id: string; title: string; steps: string[];
               status: "pending" | "accepted" | "declined" | "expired";
               decided_by: string | null; decided_at: string | null;
               result: { accepted: boolean; reason_code: string; message: string } | null };
}
type ChatReply = {
  reply: string; state: string | null /* 외부 에이전트: A2A Task 상태 TASK_STATE_... */;
  agent_id: string | null; agent_name: string | null;  // 누가 답했나
  routed: boolean;          // root에게 말했는데 Hub가 다른 에이전트에게 넘겼나
  reason: string | null;    // 라우터가 그 에이전트를 고른 짧은 이유(한국어), 없으면 null
  connected: { id: string; name: string; permissions: string[] }[];  // 이번 턴에 Hub가 연결한 에이전트
  trace: TraceStep[];       // /agents/root/chat만: 답이 나온 과정(순서대로). 다른 대화는 []
}
type TraceStep = {
  from: string; to: string;  // 에이전트 id 또는 "hub" | "root" | "user"
  kind: string;              // route | catalog | connect | a2a | chat | records | context | rule ...
  label: string;             // 한국어 한 줄(80자 이하). 원본 값·대화 문장은 넣지 않는다
}
type RouteOut = {
  agent_id: string; agent_name: string; reason: string | null;
  will_connect: boolean;     // 채팅하면 Hub가 먼저 연결한다
  needs_setup: boolean;      // 설정이 필요해서 LG Home Agent가 그렇게 답하게 된다
}
```

**LG Home Agent와의 대화는 Hub가 이어 준다(`POST /agents/root/chat`).** 폰 앱의 대화는 LG Home Agent에게 하지만, Hub가
메시지마다 답할 에이전트를 고른다: `root`(집 기기·장면·집 전반·인사와 잡담) 또는 그 사람이 Hub에서 볼 수 있는 다른 에이전트
하나다. 고르는 근거는 Agent Card(이름, 설명, 스킬의 이름·설명·예시·태그. `request:`·`context:`·`field:` 태그는 빼고)이고,
Claude Haiku(OpenRouter `HUB_ROUTER_MODEL`, temperature 0, 8초)가 `{"agent": "<id>|root", "reason": "<짧은 한국어>"}`로 답한다.
키가 없거나 `HUB_ROUTER=off`이거나 LLM이 실패·엉뚱한 id를 내면 키워드로 정한다(카드 단어와 주제 표: 먹·밥·메뉴 → 식단,
운동·걷기 → 운동, 혈당·수면 → 건강, 일정·약속 → 캘린더류; 조명·TV·에어컨 같은 집 말과 인사만 있는 말은 `root`). 사람마다
마지막으로 답한 에이전트를 15분 기억해서, 다른 쪽이 분명하지 않은 다음 질문("다른 건?")은 같은 에이전트에게 간다.
고른 에이전트가 연결되어 있지 않으면 Hub가 그 사람 이름으로 연결한다(`POST /connections`와 같은 과정, 감사 기록 `connect`의
detail `auto: chat`, 클라우드 에이전트에는 토큰 전달, Studio 에이전트는 실행). 이때는 카드의 `context:` 권한만 주고 기기 권한
(`request:`, `device:`)은 주지 않는다: 기기는 사람이 Hub에서 직접 승인해야 한다. 설정이 필요한 에이전트(필수 설정 칸)나
연결이 실패한 에이전트는 연결하지 않고, LG Home Agent 이름으로 "이 질문은 ○○ 에이전트가 답할 수 있는데, Agent Cloud(Hub)에서
먼저 설정해야 해요"라고 답한다. 그 밖의 `/agents/{id}/chat`은 지금처럼 그 에이전트와 바로 대화한다(`routed: false`).
대화 문장과 라우터의 이유는 Hub가 저장하지도 로그에 남기지도 않는다(로그에는 에이전트 id와 판단 방식 `llm`·`keywords`·`hint`·`given`만).

**답이 나온 과정(`trace`).** Hub가 자기 단계를 적고 답한 에이전트의 단계를 끼워 넣는다. 예(식단):
`hub → diet catalog "Agent Card에서 '메뉴 추천' 스킬을 찾음"`, (연결했으면) `hub → diet connect "우리 집에 연결 (기기 권한 없음)"`,
`root → diet a2a "A2A SendMessage로 질문 전달"`, 에이전트의 단계(`diet → health a2a "context.query: 혈당 추세"`,
`health → diet a2a "혈당 추세: 빠르게 오르는 중"` …), `diet → root a2a "답 (TASK_STATE_COMPLETED)"`. 에이전트의 단계는 그 에이전트가
결과 DataPart에 담은 `trace`(같은 모양)에서 오고, Hub는 `from`·`to`가 Hub가 아는 에이전트 id(또는 `hub`·`root`·`user`)이고
`kind`가 짧은 소문자 이름인 것만, 네 문자열만(라벨은 한 줄 80자까지) 최대 8개 옮긴다. LG Home Agent가 직접 답하면
`hub → root route` 한 단계다.

### 5.2 Hub (에이전트 연결)

- `POST /agents/discover {card_url, id?}`: 카드의 `request:`·`context:` 태그가 권한 목록이 된다(모르는 기기는 422 `INVALID_CARD`).
- `POST /connections {agent_id, permissions?}`: 카드 호스트가 `HUB_PARTNER_HOSTS`에 있으면 토큰을 에이전트에 전달하고
  (`POST <base>/hub/connection`), 응답은 `token: null, launch: "handed_over"`(실패하면 연결은 유지하고 `launch: "handover_failed: …"`).
- `DELETE /connections/{id}`: 위 에이전트에는 `DELETE <base>/hub/connection`(Bearer `hub_key`)도 보낸다.
- LG Home Agent에서 기기 일부만 넘기기: Studio 에이전트를 연결할 때 `device:` 권한이 `root`의 기기와 겹치면, `root`의 연결을
  끊지 않고 그 기기만 옮긴다(감사 기록 `handover`).

### 5.3 클라우드 에이전트 (partners, 각자의 `<base>`)

| 메서드 | 경로 | 인증 | 설명 |
|---|---|---|---|
| GET | `/.well-known/agent-card.json` | 없음 | 카드 |
| POST | `/a2a/v1` | Bearer(에이전트 토큰 또는 `hub_key`) | A2A JSON-RPC. `hub_key`(사람 대신 Hub)만 `user.decision`, `records.*`, 대화(TextPart)를 보낼 수 있다 |
| POST / DELETE | `/hub/connection` | 본문의 토큰을 Hub로 확인 / Bearer `hub_key` | 토큰 전달·회수 |
| POST | `/sim/reset {run}` | Bearer `SCENARIO_TOKEN` | 시나리오 처음으로 |
| POST | `/sim/scene {run, scene, clock}` | Bearer `SCENARIO_TOKEN` | 그 장면을 이끄는 에이전트만 일을 시작하고, 자기 A2A 흐름이 끝나면 `{ok, request_id}`를 돌려준다 |
| GET | `/health` | 없음 | `{ok, ready}` (`ready` = Hub 토큰을 받았는가) |

### 5.4 runner (:18700, Bearer `RUNTIME_TOKEN`)

지금 launcher와 같은 계약에 두 가지를 더한다.
- `POST /launch {id, token, files?}`: `files`(`{"openclaw.json5": "...", "AGENTS.md": "...", "agent.json": "..."}`)가 있으면
  `agents/generated/<id>/`에 쓰고 띄운다. 클라우드 Studio와 집이 디스크를 공유하지 않기 때문이다. Hub는 Studio의
  `GET /drafts/{id}/files`(runtime 토큰)로 파일을 받아 함께 보낸다.
- `GET /health` → `{ok, agents: [id...]}`.

### 5.5 Collector

- `GET /flows?prefix=<run>-`: 한 실행의 흐름 목록.
- 에이전트가 사람과 주고받은 일은 `to`/`from`이 `"user"`인 이벤트로 남긴다(필드 이름만, 문장은 남기지 않는다).

## 6. 시연에서 직접 써 보기 (LG 체험)

시연에서는 LG 분들이 자기 폰으로 폰 앱을 열어 직접 써 본다.

- **주소:** 화면 두 개는 각자 Vercel 프로젝트로 배포한다(`vercel --prod`): Agent Cloud(Hub와 Studio가 한 플랫폼, Hub의 "+"가
  Studio로 간다)와 폰 앱(경로 `/home`). 백엔드(Hub·Studio·Collector, 집 기기 읽기)는 AWS CloudFront 한 도메인의 `/hub`,
  `/studio`, `/collector`, `/gateway`이고, 화면의 서버 쪽 프록시만 부른다. 로컬은 `http://127.0.0.1:3000`, `:3001/home`.
  앱끼리의 주소는 서버 환경 변수 `CLOUD_APP_URL`, `HOME_APP_URL`로 정한다. (발표용 showcase 화면은 2026-11-29에 뺐다.)
- **계정:** `scripts/demo_seed.sh`가 체험용 계정 `lg01`~`lg10`(비밀번호 `.env`의 `DEMO_PASSWORD`)을 만든다. `HUB_SIGNUP_CODE`가
  있으면 그 코드로 직접 가입할 수도 있다. 집은 하나라서 모두 같은 집을 본다(수락은 먼저 누른 사람 것, 나중 사람은 409).
- **해 볼 수 있는 것:** 저녁 시나리오를 큰 화면(Agent Cloud `/scenario`)으로 보면서 폰 대화에서 제안을 수락하기, LG Home Agent와 대화하기
  ("거실 조명을 간접 조명으로 바꿔 줘"), 외부 연결 탭에서 기존 A2A 에이전트를 찾아 권한을 승인하고 설치한 뒤 대화하기.
- **기존 A2A 에이전트(생태계):** 공개된 오픈소스 A2A v1.0 에이전트를 이미지 그대로 띄워 카탈로그에 올린다. inference-gateway의
  `google-calendar-agent`(mock 모드, Google 계정 없음), `n8n-agent`, `documentation-agent`, `mock-agent`, 가능하면 `browser-agent`.
  LLM은 OpenAI 호환 주소로 OpenRouter의 Claude Haiku를 쓴다. 로컬은 compose 서비스, AWS는 ECS 서비스 `ecosystem`이다.
  `scripts/demo_seed.sh`가 Agent Card 주소로 등록(`POST /agents/discover`)하고 공유(`POST /agents/{id}/share`)해서 모든 계정의
  카탈로그에 보이게 한다. 설치(연결)는 사람이 한다. A2A v0.3만 말하는 에이전트는 받지 않는다(CLAUDE.md: v1.0만).
- **Hub의 외부 에이전트 대화:** `POST /agents/{id}/chat {message}`를 외부 에이전트에도 허용한다(연결된 경우). Hub가 그 에이전트가
  카드에 적은 인터페이스 주소(`supportedInterfaces[].url`, `/a2a/v1`로 끝난다고 가정하지 않는다)로 TextPart 하나의
  `SendMessage`를 보내고, 사람·에이전트마다 `contextId`를 이어 써서 여러 번 주고받는다. 답이 `TASK_STATE_WORKING`이면 끝날 때까지
  `GetTask`로 확인한다(최대 90초). 답 문장은 Message 또는 Task의 artifacts/상태 메시지의 TextPart에서 읽는다. 연결할 수 없으면
  502 `AGENT_UNREACHABLE`. 이를 위해 Hub는 외부 에이전트의 카드 주소와 A2A 주소를 따로 저장한다.

## 7. Studio 에이전트: 클라우드 실행, 설치, 설정

- **만들면 바로 뜬다:** Studio에서 승인하면 Hub가 등록하고, 클라우드 실행기(`runtime`, `RUNNER_MODE=cloud`)에
  `POST /deploy {id, files}`로 올린다. 에이전트는 공개 주소 `<CLOUD_URL>/agents/<id>`를 갖고, 카드는
  `<CLOUD_URL>/agents/<id>/.well-known/agent-card.json`, A2A는 `<CLOUD_URL>/agents/<id>/a2a/v1`이다. Studio 화면에 링크와 카드 주소를 보여 준다.
- **추가만 누르면 설치:** 사람이 Hub에서 "추가"(연결)를 누르면 Hub가 토큰을 발급해
  `POST /launch {id, token, settings, connection_id}`로 넘기고(`settings`는 text·secret 값만, Google 로그인은 Hub에 남음),
  그때부터 에이전트가 일한다. 해제하면 `DELETE /launch/<id>`(카드는 남음), 삭제하면 `DELETE /deploy/<id>`. 실행기가 에이전트를 잃었으면
  (재시작) Hub가 Studio `GET /drafts/{id}/files`로 파일을 받아 다시 올리고, 대화 중이면 새 토큰으로 다시 띄운다.
- **Studio가 만드는 것:** 루틴(정해진 시각에 켜기·끄기를 LG Home Agent에게 부탁)과 비서(대화)뿐이다. 기기를 맡는 에이전트를 원하는 요청은
  "기기는 LG Home Agent가 맡아요. 정해진 시각에 기기를 켜고 끄는 일은 루틴으로 만들어 주세요."로 거절한다. 승인 응답은 `link`, `card_url`, `a2a_url`.
- **비서가 쓰는 데이터(LLM이 고정 목록에서 고르고, 코드가 권한으로 바꾼다):** Studio의 LLM이 양식의 `sources`를 정해진 목록
  (`studio/templates.py` `SOURCES`)에서만 고른다: `calendar.read`(내 Google 캘린더 일정 보기), `calendar.write`(새 일정 만들기, 보기도
  포함), `gmail.read`(내 Gmail 찾아 읽기). 목록에 없는 값은 버려진다(`studio/slots.py`). 코드가 고른 것을 그대로 옮긴다: Google 로그인 설정
  하나(`scopes`는 정확히 그 범위: `calendar.readonly`, 만들기면 보기까지 되는 `calendar.events` 하나, `gmail.readonly`), 도구(보기
  `google_calendar_events`, 만들기 `google_calendar_create_event`, Gmail `gmail_messages`·`gmail_read`), `needs`, 요약 줄, AGENTS.md 규칙
  (일정은 제목·날짜·시간을 다시 말하고 사람이 좋다고 한 뒤에만 만들고, 지우거나 바꾸는 도구는 없다). 능력 잠금(`harness.check_agent`)이 도구를
  그 범위에 묶는다(만들기 도구는 `calendar.events`가 있을 때만).
  고를 것이 빠졌으면(메일만 말하고 서비스는 말하지 않음 등) LLM이 묻는다: `status: "clarify"`, 그 LLM이 쓴 `question`(예: "어떤 메일을
  확인할까요?")과 `options`(예: `["Gmail", "Outlook", "네이버 메일"]`). 답(`POST /drafts/{id}/answer {answer}`)은 원래 요청과 그 질문을
  함께 LLM이 다시 판단한다. 목록에 없는 서비스·데이터·동작이 필요하면(Outlook, 네이버 메일, Slack, 카카오톡, Notion, Google Drive, 문자,
  웹 검색, 뉴스, 날씨, 메일 보내기, 일정 지우기 …) LLM이 `outcome: "unsupported"`와 빠진 것의 이름 `outside`, 그것을 정확히 말하는 한국어
  `reason`을 쓴다(이유가 없으면 코드가 `outside`로 쓴다; `outside`가 있는 초안은 만들지 않는다). 질문·선택지·이유·이름은 길이를 자르고
  `harness.check_text`를 거친다. 데이터에 닿지 못하면서 읽는 척하는 비서는 만들지 않는다. 로그인이 필요한 초안은
  `needs: [{kind: "login", provider: "google", service: "Gmail" | "Google 캘린더", scopes: [범위 URL], why: "<한 줄>"}]`(원천마다 하나,
  없으면 `[]`)로 알리고, 요약은 그 에이전트가 실제로 하는 일과 못 하는 일, 가진 도구를 그대로 말한다(예: "Gmail에서 최근 메일을 읽기 전용으로
  찾아 읽고 요약·질문에 답해요", "새 일정은 제목·날짜·시간을 먼저 말해 주고, 내가 좋다고 한 뒤에만 만들어요", "일정을 지우거나 바꾸지 않아요").
  키가 없을 때(`STUDIO_LLM=rules`)만 몇 개의 키워드가 LLM 대신 정한다.
- **기기는 부탁만:** Studio 에이전트는 기기를 소유하지 않는다. 설치할 때 승인받은 `request:<entity>` 기기만 LG Home Agent에게
  `device.control`로 부탁한다(운동·식단·건강 에이전트와 같은 방식).
- **설정 칸:** 에이전트가 설치에 필요한 설정을 선언하면(Hub 에이전트 필드 `settings_schema`:
  `[{name, label, type: "text" | "secret" | "oauth", provider?: "google", required, help?}]`), 연결 화면에 입력 칸이 나온다.
  값은 `POST /connections {agent_id, permissions, settings}`, 나중에 `PUT /connections/{id}/settings`로 저장한다. Hub는 비밀 값을
  `HUB_SECRET`에서 만든 키로 암호화해 두고, 화면에는 다시 보여 주지 않는다: 연결과 에이전트 출력의
  `settings_status`는 `{name: {saved, email}}`(email은 Google 설정에만, 연결한 사람에게만)이다. `PUT`은 `{"settings": {name: 값 | null}}`
  (null·빈 값은 지움, Google 설정을 지우면 계정 연결 해제). 실행기에는 `/launch`와
  `PUT /agents/<id>/settings`로 전달한다. 외부 A2A 에이전트는 카드의 표준 `securitySchemes`(API 키, HTTP Bearer·Basic → secret,
  Google OAuth/OIDC → Google 로그인, 그 밖의 OAuth → `unsupported: true`)를 설정 칸으로 보여 주고, Hub가 그 에이전트를 부를 때
  그 방식대로 붙인다. Hub가 토큰을 전달한 에이전트(`HUB_PARTNER_HOSTS`)와의 대화는 `Bearer <hub_key>`로 부른다.
- **Google 계정 연결:** 설정 타입 `oauth`(provider `google`)는 "Google 계정 연결" 버튼이다. 화면이
  `POST /oauth/google/start {connection_id}`(연결 전이면 `{agent_id}`)로 받은 `{url}`로 이동하고, Google은 Agent Cloud의
  `/api/oauth/google/callback`으로 돌아오며, 그 서버 라우트가 `{code, state}`를 Hub `POST /oauth/google/callback`으로 넘긴다
  (세션이 없어도 서명된 state가 사람을 정함; 응답 `{agent_id, connection_id}`, 연결 전이면 `connection_id: null`이고 그 로그인은
  연결할 때 붙는다). Hub는 refresh token을 암호화해 연결에 저장하고, 에이전트는 필요할 때 자기 Hub 토큰으로
  `GET /connections/{id}/oauth/google/token`을 불러 짧은 access token만 받는다(`{access_token, expires_in}`; 클라이언트 비밀 값과
  refresh token은 Hub 밖으로 안 나감, 캘린더 읽기 권한을 허용하지 않으면 422 `GOOGLE_SCOPE_MISSING`).
  Studio 비서 에이전트는 자기 Google 로그인의 `scopes`에 맞는 도구만 쓴다(`agents/runner` google.ts, gmail.ts):
  `calendar.readonly`(범위가 없는 예전 설정도) → `google_calendar_events`, `calendar.events` → `google_calendar_events`와
  `google_calendar_create_event {summary, start, end? | duration_minutes?, description?, location?}`(기본 받은 캘린더에 한 개, Asia/Seoul,
  `{id, summary, start, end, link}`; 바꾸기·지우기 도구는 없음), `gmail.readonly` → `gmail_messages {query?, max?}`(Gmail 검색어,
  기본 받은편지함, 1~20개: id, 보낸 사람, 제목, 날짜, 미리보기, 안 읽음)와 `gmail_read {id}`(보낸 사람, 받는 사람, 제목, 날짜, 본문 텍스트
  4000자까지). 일정과 메일 내용은 그 에이전트의 사용자와의 대화에만 나오고, 다른 에이전트·로그·Collector로는 가지 않는다.
  시연에서는 일단 사용자(팀) 계정으로 연결해 둔다. 준비물: Google Cloud OAuth 클라이언트(웹 애플리케이션, Calendar API와 Gmail API 사용,
  리디렉션 URI = Agent Cloud 주소 + `/api/oauth/google/callback`). `gmail.readonly`는 Google의 제한된(restricted) 범위다: OAuth 동의 화면에
  이 범위를 넣어야 하고, 앱이 검증되기 전(테스트 모드)에는 동의 화면의 테스트 사용자로 등록한 Google 계정만 로그인할 수 있다.

## 8. 설정 값 (.env)

| 이름 | 쓰는 곳 | 뜻 |
|---|---|---|
| `HUB_SECRET` | Hub | `hub_key` 계산용 비밀 |
| `HUB_PARTNER_HOSTS` | Hub | 토큰을 직접 전달할 에이전트 호스트(쉼표 목록). 로컬 `workout,diet,health`(compose 서비스 이름), AWS `partners.swe.internal` |
| `SCENARIO_TOKEN` | Hub, partners | 시나리오 실행기 → 에이전트 `/sim/*` |
| `PARTNER_LLM` | partners | `on`(기본) / `off`(고정 문장만, 테스트·리허설) |
| `HUB_SIGNUP_CODE` | Hub | 비어 있지 않으면 회원가입에 이 코드가 필요 |
| `CLOUD_URL` | 스크립트, 문서 | CloudFront 주소(백엔드 공개 주소, `infra/aws/60_edge.sh`가 알려 줌) |
| `DEMO_PASSWORD` | `scripts/demo_seed.sh` | 체험용 계정 `lg01`~`lg10`의 비밀번호 |
| `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET` | Hub | Google 계정 연결용 OAuth 클라이언트(없으면 버튼이 "설정되지 않음") |
| `GOOGLE_OAUTH_REDIRECT_URI` | Hub, Agent Cloud | Agent Cloud 주소 + `/api/oauth/google/callback` |
| `RUNNER_MODE`, `PUBLIC_BASE_URL` | 실행기 | `home`(집, 기본) / `cloud`(Studio 에이전트, 공개 주소 기준) |
| `RUNTIME_PUBLIC_BASE_URL` | Studio | Studio 에이전트의 공개 주소 기준(`<값>/agents/<id>`로 등록). 로컬 `http://127.0.0.1:18700`, AWS는 CloudFront 주소 |
| `HUB_LAUNCHER_URL` | Hub | Studio 에이전트를 돌리는 실행기 제어 주소(AWS `http://runtime.swe.internal:18700`). 그 카드도 여기서 읽는다 |
| `HUB_HOME_RUNNER_URL` | Hub | LG Home Agent와의 대화를 받는 집 실행기(AWS `http://home.swe.internal:18700`, 비면 `HUB_LAUNCHER_URL`) |
| `HUB_STUDIO_URL` | Hub | 실행기가 잃은 에이전트의 파일을 Studio에서 다시 받을 때(로컬 `http://studio:8500`) |
| `HUB_DISCOVER_HOSTS` | Hub | `/agents/discover`가 카드를 가져올 수 있는 호스트(쉼표 목록, 비면 제한 없음). AWS는 partners·ecosystem 호스트만 |
| `HUB_ROUTER` | Hub | `off`면 LG Home Agent 대화의 라우팅을 키워드로만 한다(기본: `OPENROUTER_API_KEY`가 있으면 Claude Haiku, 실패하면 키워드) |
| `HUB_ROUTER_MODEL` | Hub | 라우팅 모델(기본 `anthropic/claude-haiku-5.5`). 주소는 `OPENROUTER_BASE_URL`(기본 `https://openrouter.ai/api/v1`) |
