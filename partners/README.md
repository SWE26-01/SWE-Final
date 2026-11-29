# partners: 운동·식단·건강 에이전트

저녁 협업 시나리오([docs/evening-scenario.md](../docs/evening-scenario.md))의 클라우드 에이전트 3개다.
Python `a2a-sdk` 1.2.2로 만든 A2A v1.0 에이전트이고(집의 TypeScript 에이전트와 다른 프레임워크 = 상호운용),
메시지 규칙은 [spec/home-a2a.md](../spec/home-a2a.md)를 따른다. 이미지 하나로 세 에이전트를 띄운다.

```
python -m partners workout   # :9101
python -m partners diet      # :9102
python -m partners health    # :9103
```

판단은 정해진 규칙(매번 같은 결과)이고, 사람에게 보일 문장만 Claude Haiku가 결론 라벨로부터 만든다.
원본 기록(식사 내용, 혈당·심박 수치, 인바디)은 각 에이전트 밖으로 나가지 않는다.

## 각 에이전트가 아는 것과 나누는 것

| 에이전트 | 가진 원본(밖으로 안 나감) | 공개 필드 `field:` | 읽는 필드 `context:` | 요청할 기기 `request:` |
|---|---|---|---|---|
| `workout` 운동 | 인바디, 운동 기록, 오늘 계획 | `plan_today`(`strength_40`\|`walk20_stretch10`), `session_state`(`idle`\|`walking`\|`stretching`\|`done`) | `health.body_state`, `health.heart_rate_zone`, `diet.minutes_since_meal` | `living_tv`, `living_tv_content`, `living_tv_speed`, `living_light`, `living_light_scene`, `living_music` |
| `diet` 식단 | 식사 기록(음식, 탄수화물·단백질·지방 g) | `meal_balance`(`carb_heavy`\|`balanced`\|`protein_rich`), `minutes_since_meal`(정수) | `health.glucose_trend` | `living_announcement` |
| `health` 건강 | 혈당, 심박, 스트레스, 수면 | `glucose_trend`(`rising_fast`\|`stable`\|`falling`), `heart_rate_zone`(`below`\|`in_target`\|`above_target`), `body_state`(`ok`\|`caution`\|`rest`), `stress`(`normal`\|`high`) | `diet.meal_balance`, `workout.session_state` | `living_tv_content`, `living_light_scene`, `living_music`, `bedroom_light`, `bedroom_ac`, `bedroom_ac_temperature`, `bedroom_sleep_mode` |

- 기기 이름은 카드와 메시지에서 entity id 전체다(예: `request:input_select.living_music`). 파트너 쪽에서 기기 id는
  `config.yaml`에만 있다.
- 가상 인물의 원본 기록은 `data/<agent>/`의 CSV·JSON 파일("내 기록")에만 있고, 각 에이전트는 자기 폴더만 읽는다.
  시작할 때와 `/sim/reset` 때 작업 폴더(`/tmp`, `PARTNERS_WORK`)로 복사하고 쓰기는 거기에만 하므로 레포 파일은 바뀌지
  않는다. 결론은 `partners/rules.py`가 만든다
  (예: 탄수화물 에너지 비율 60% 이상 → `carb_heavy`, 20분 동안 10분당 15 mg/dL 이상 상승 → `rising_fast`).
- 카드는 권한이 아니다. 실제 허용은 사람이 Agent Cloud에서 연결할 때 승인한 `context:`·`request:` 권한이다.
  필드는 Hub의 `GET /runtime/acl/<자기 id>`로, 기기는 LG Home Agent가 Hub로 확인한다.
- 카드의 스킬 순서는 사람이 화면의 기능 탭에서 읽는 순서다: 에이전트 고유 스킬(`config.yaml` `skills`) → 기록 남기기 →
  조언 → 기록 보기 → 다른 에이전트와 결론 나누기. Hub와 LG Home Agent는 순서와 상관없이 모든 스킬의 태그를 읽는다.

## 내 기록 읽기·쓰기 (`records.*`)

카드에 스킬이 두 개 더 있다: `<agent>.records.read`, `<agent>.records.write`(태그 `records:read`/`records:write`와 기록
종류, 입력은 `text/plain`과 Home A2A DataPart). 원본 기록은 **그 사람에게만** 간다: Hub가 이 에이전트의 `hub_key`로
보낸 요청만 받고, 다른 에이전트 토큰이면 `FIELD_NOT_ALLOWED`다.

| 방식 | 예 | 답 |
|---|---|---|
| DataPart | `{"type":"records.read","kind":"glucose","since":"2026-11-30","limit":20}` | `records` 목록(최신순, 시나리오 시계까지) |
| DataPart | `{"type":"records.write","kind":"meals","record":{"food":"라면"}}` | 저장한 `record`(음식표에서 영양 성분을 채움) |
| 대화(TextPart) | "내 혈당 기록 보여줘", "이번 주 운동 기록", "저녁에 라면이랑 김밥 먹었어", "혈당 150 쟀어" | 한국어 답 + 결과 DataPart |
| 대화: 조언 | "뭘 먹으면 될까", "오늘 운동 뭐 할까", "요즘 혈당 어때" (카드 스킬 `diet.recommend`·`workout.recommend`·`health.summary`) | 규칙으로 만든 한국어 답 + 결과 DataPart의 `trace` |

폰 앱의 외부 에이전트 대화 탭에서 말하면 Hub(`POST /agents/{id}/chat`)가 `hub_key`로 전달한다. 대화 이해는 키워드 규칙
(`chat.py`, LLM 없음)이고, 기록 값은 LLM·로그·Collector로 가지 않는다. 걷기 20분이 끝나면 운동 에이전트가 운동 기록에
스스로 적는다. 새 실행(`reset`)은 그동안 쓴 기록을 잊는다.

조언(`recommend`)은 LLM 없이 규칙으로 만든다. 식단은 오늘 식사의 탄수화물 비율, 건강 에이전트의 `glucose_trend`, 시간대로
음식표(`data/diet/foods.csv`)에서 2~3가지를 고르고, 운동은 오늘 계획·진행 중인 운동·건강의 `body_state`·식단의
`minutes_since_meal`로, 건강은 자기 최근 기록과 추세 라벨로 답한다(끝에 "건강 안내는 참고용이고 진단·약 조절은 의료진과
상의하세요."). 필요한 결론은 그 자리에서 `context.query`로 묻고(`ADVICE_TIMEOUT` 3초, 못 받으면 앞서 받은 값), 답 끝에 그 과정을
한 문장으로 말하며, 결과 DataPart의 `trace`에 단계를 라벨로만 담는다(Hub가 LG Home Agent 대화에 보여 준다).

## 장면별로 하는 일

`request_id`는 `<run>-<HHMM>[/<단계>]`이다. 장면 하나가 `<run>-<HHMM>`이고, 그 아래 단계(`share`, `ask`, `announce`,
`accept` …)가 `/<단계>`를 붙인다. 한 단계의 `device.control`은 기기마다 하나씩, 모두 같은 `request_id`를 쓴다.
다른 에이전트는 받은 메시지의 `request_id`로 실행 id와 시나리오 시각을 알기 때문에, `/sim/scene`은 이끄는 에이전트만 받으면 된다.

| 장면 | 이끄는 에이전트 | A2A 흐름 | `root`에게 보내는 요청 | 폰 대화 |
|---|---|---|---|---|
| `meal` 19:30 | diet | diet → health·workout `context.update`(`/share`), health가 diet에게 `glucose_trend`를 보냄(못 받으면 diet가 묻는다, `/ask`) | `living_announcement=meal_warning` (`/announce`) | 식단 알림 |
| `plan` 19:35 | workout | workout → health(`body_state`, `heart_rate_zone`)·diet(`minutes_since_meal`) `context.query` (`/ask`) | — | 운동 **제안**(Task `INPUT_REQUIRED`) |
| 수락 | workout | Hub → workout `user.decision`, 끝나면 `session_state=walking`을 health에 | TV 켜기, `walking`, 조명 켜기, `bright`, `upbeat` (`<run>-1935/accept`) | 결과(Task 결과) |
| `pace` 20:00 | health | health → workout `heart_rate_zone=above_target` (`/share`), workout이 이어서 요청 | `tv_speed=slow`, `music=moderate` (`/pace`) | 건강 알림 |
| `stretch` 20:10 | workout | workout → health `session_state=stretching` | `tv_content=stretching`, `light_scene=soft` (`/stretch`) | — |
| `relax` 21:30 | health | health → workout `session_state` 묻기, `body_state=rest` 공유 | 수락 후 `indirect`, `calm`, `breathing` (`<run>-2130/accept`) | 건강 **제안** |
| `bedtime` 22:30 | health | — | 침실 조명 끄기, 에어컨 켜기, 26°C, 수면 모드 켜기 (`/bedtime`) | 건강 알림 |
| `morning` 07:00 | diet, workout | workout → health `body_state` 묻기 | `living_announcement=morning_tip` → **`SAFETY_POLICY` 거절** → 대화 메시지로 대신 | 메시지 2개 |

**reset**(`/sim/reset {run}`): 열린 제안을 만료시키고, 상태를 처음으로 되돌리고, 자기 기기를 처음 값으로 되돌린 뒤
(`<run>-reset/<agent>`; workout: TV·조명 off, `none`/`normal`/`silent`; diet: announcement `none`; health: 침실 조명 off,
에어컨 off, 24°C, 수면 모드 off, light_scene `normal`), 읽는 필드를 다시 구독한다.

장면이 끝나면 이끄는 에이전트가 Collector에 `dir: "rule", rule: "scene=<id>"` 이벤트(장면의 `request_id`)를 남긴다.

## 엔드포인트 (각자의 `<base>`)

| 메서드 | 경로 | 인증 | 설명 |
|---|---|---|---|
| GET | `/.well-known/agent-card.json` | 없음 | 표준 필드만 있는 카드. `name`은 id, `supportedInterfaces[0].url`은 `<PUBLIC_URL>/a2a/v1` |
| POST | `/a2a/v1` | Bearer: 다른 에이전트의 Hub 토큰 또는 이 에이전트의 `hub_key` | A2A v1.0 JSON-RPC(`SendMessage`, `GetTask` …), `A2A-Version: 1.0` 필수 |
| POST | `/hub/connection` | 본문의 토큰을 Hub `POST /tokens/verify`로 확인 | `{agent_id, token, hub_key}` 받기 → 200 `{ok, agent, ready}`, 403, 422, 502 `HUB_UNREACHABLE` |
| DELETE | `/hub/connection` | Bearer `hub_key` | 토큰과 키를 버린다 → 200 `{ok, ready: false}` |
| POST | `/sim/reset` | Bearer `SCENARIO_TOKEN` | `{run}` → `{ok, request_id: "<run>-reset", reason_code}` |
| POST | `/sim/scene` | Bearer `SCENARIO_TOKEN` | `{run, scene, clock?}` → 이끄는 에이전트면 자기 A2A 흐름이 끝난 뒤 `{ok, request_id, reason_code, led: true}`, 아니면 `{ok: true, request_id: null, led: false}`. 409 `NOT_READY`·`BUSY`, 404 `UNKNOWN_SCENE` |
| GET | `/health` | 없음 | `{ok, ready, agent}` (`ready` = Hub 토큰이 있는가) |

- 토큰이 없거나 모르는 토큰이면 HTTP 401, Hub에 물어볼 수 없으면 503이다(`GetTask`·`CancelTask`까지 막는다).
- 토큰이 가리키는 에이전트가 SDK의 Task 주인이다. 다른 에이전트가 만든 Task는 보이지 않는다(`-32001` Task not found).
- 결과는 언제나 `artifacts[0].parts[0].data` 하나다. 숫자는 protobuf를 거쳐 실수로 보인다(26 → 26.0). 이 패키지의 클라이언트는 정수로 되돌린다.

## 사람에게 제안하기 (spec 5절)

1. 에이전트가 Task를 만들어 자기 Task 저장소에 `TASK_STATE_INPUT_REQUIRED`로 둔다. 주인은 Hub(`hub_key`로 부르는 쪽)다.
   상태 메시지에 TextPart(문장)와 DataPart `user.proposal`이 있다.
2. `POST /inbox`에 `{text, run, clock, request_id, proposal: {proposal_id, title, steps, task_id, context_id, expires_at}}`.
3. Hub가 `SendMessage{message: {taskId, contextId, role: ROLE_USER, parts: [{data: {type: "user.decision", proposal_id, decision}}]}}`를
   `Authorization: Bearer <hub_key>`, `A2A-Version: 1.0`으로 보낸다. a2a-sdk 1.2.2의 `DefaultRequestHandler`가 저장된 Task를 이어 받는다
   (2026-11-29 확인, `tests/test_proposal.py`). 그래서 `user.proposal.open` 같은 우회는 필요 없다.
4. 답은 Task 하나다.
   - 수락: 단계의 기기 요청을 보내고 `TASK_STATE_COMPLETED`, `{accepted, reason_code: OK | PARTIAL | <첫 거절 코드>, message, results}`
     (`accepted`는 모든 요청이 받아들여졌을 때만 `true`)
   - 거절: `TASK_STATE_COMPLETED`, `{accepted: false, reason_code: DECLINED, message}`
   - 만료(`expires_at`이 지남, 새 실행으로 reset, 연결 해제): `TASK_STATE_CANCELED`, `{accepted: false, reason_code: EXPIRED, message}`
   - 이미 결정된 Task: JSON-RPC 오류 `-32004`, 모르는 Task(에이전트 재시작 등): `-32001`
   - `user.decision` 형식이 틀리면 Task는 `INPUT_REQUIRED`로 남고 결과는 `BAD_REQUEST`다.

## 대화 문장

`partners/messages.py`의 고정 한국어 문장을 기본으로, `PARTNER_LLM=on`이고 `OPENROUTER_API_KEY`가 있으면 Claude Haiku
(`anthropic/claude-haiku-5.5`, 온도 0, 4초)가 같은 결론 라벨로 다시 쓴다. 라벨에 없는 숫자, 건강 단위(mg/dL, bpm, kcal, g, % …),
진단·약 관련 말이 있으면 버리고 고정 문장을 쓴다. 답은 (문장 종류, 라벨)마다 캐시한다. 문장은 로그에 남기지 않는다.

## Hub와 Collector에 기대하는 것

- Hub가 발급한 토큰을 호출자로 인정: `POST /tokens/verify {token}`(Bearer 자기 토큰, 답 `{active, agent_id, connection_id, permissions}`),
  `GET /runtime/acl/<id>`(`{요청자: [필드]}`), `GET /runtime/peers`, `POST /inbox`(201).
- 연결 시 `POST <base>/hub/connection {agent_id, token, hub_key}`, 해제 시 `DELETE <base>/hub/connection`(Bearer `hub_key`).
  로컬 compose에서는 `HUB_PARTNER_HOSTS=workout,diet,health`다(서비스 이름이 호스트).
- 시나리오 실행기: 모든 에이전트에 `/sim/reset`, 장면마다 이끄는 에이전트에 `/sim/scene`(`morning`은 diet와 workout 둘 다).
  수락 장면은 `plan`(19:35)의 흐름 `<run>-1935`에, 호흡 가이드는 `<run>-2130`에 이어 붙는다.
- Collector `POST /events`(Bearer 자기 Hub 토큰): `services/collector/events.py`의 필드만, `message`는 보내지 않는다.
  사람과 주고받은 일은 `to`/`from`이 `"user"`이고 `type`은 `user.message`(알림), `user.proposal`, `user.decision`이다.

## 설정 (환경 변수)

| 이름 | 기본값 | 뜻 |
|---|---|---|
| `PUBLIC_URL` | `http://127.0.0.1:<port>` | 카드에 적을 자기 주소 |
| `HUB_URL`, `COLLECTOR_URL` | 비어 있음(끔) | Agent Hub, Event Collector |
| `ROOT_URL` | `http://127.0.0.1:19040/plugins/a2a` | LG Home Agent의 `<base>` |
| `WORKOUT_URL`, `DIET_URL`, `HEALTH_URL` | `http://127.0.0.1:<port>` | 다른 파트너(없으면 Hub `GET /runtime/peers`) |
| `SCENARIO_TOKEN` | 비어 있음(`/sim` 503) | 시나리오 실행기 → `/sim/*` |
| `PARTNER_LLM` | `on` | `off`면 고정 문장만 |
| `OPENROUTER_API_KEY`, `PARTNER_LLM_MODEL` | —, `anthropic/claude-haiku-5.5` | 대화 문장 |
| `PARTNERS_CONFIG`, `PARTNERS_DATA`, `PARTNERS_WORK` | `config.yaml`, `data/`, 임시 폴더 | 다른 설정, 기록 원본, 쓰기용 작업 폴더 |

## 로컬에서 돌리기

```bash
# 레포 밖에 venv (macOS의 non-ASCII 경로 문제를 피한다)
uv venv --python 3.12 /tmp/venv-partners
uv pip install --python /tmp/venv-partners/bin/python -e "partners[dev]"

cd partners
/tmp/venv-partners/bin/ruff check . && /tmp/venv-partners/bin/pytest   # 네트워크 없이 돈다

# 하나만 띄우기 (Hub가 없으면 ready:false)
PARTNER_LLM=off /tmp/venv-partners/bin/python -m partners diet --port 9102
```

전체는 루트에서 `docker compose up -d --build`(서비스 `workout`, `diet`, `health`, 포트는 127.0.0.1:9101~9103)로 뜬다.
에이전트는 Agent Cloud에서 연결해야 토큰을 받는다. 다시 시작하면 토큰을 잃으니(`ready: false`) 다시 연결한다.

## 파일

```
config.yaml          에이전트·기기·장면·권한·단계 (docs/evening-scenario.md와 같게)
data/<agent>/        가상 인물의 기록 (여기에만): health 혈당·심박·수면·스트레스, diet 식사·음식표·아침 계획,
                     workout 운동·인바디·계획
partners/
  __main__.py        python -m partners <id>
  server.py          HTTP: 카드, /a2a/v1(인증 + SDK 요청 처리기), /hub/connection, /sim/*, /health
  agent.py           Partner(공통) + Workout·Diet·Health(장면 규칙)
  rules.py           원본 → 결론 라벨 (결정적, I/O 없음)
  context.py         context.* 발행·구독·STALE
  client.py          보내는 A2A (SDK 클라이언트)
  hub.py             Hub(토큰, ACL, 대화함)와 Collector 이벤트
  tasks.py           Task 저장소와 호출자(주인)
  llm.py, messages.py  대화 문장 (Haiku + 고정 문장, 가드)
  card.py, codec.py, config.py, feed.py
tests/               가짜 Hub·Collector·LG Home Agent와 실제 HTTP로
```
