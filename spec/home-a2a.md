# Home A2A 메시지 v1

이 문서는 A2A v1.0 위에서 스마트홈 에이전트가 상태(결론)를 공유하고, 기기 소유권과 정책에 따라 협업하는 규약이다.
A2A 표준 구조(Agent Card, `SendMessage`, Task, DataPart)는 그대로 쓰고, 이 문서는 아래만 정한다.
- Agent Card의 표준 `skills[].tags`에 무엇을 적는가(1절)
- DataPart에 담는 메시지와 처리 규칙(3~4절)
- 사람에게 제안하고 수락을 받는 방법(5절), Hub와 클라우드 에이전트의 연결(6절)

A2A 확장(`capabilities.extensions`, `A2A-Extensions` 헤더)은 쓰지 않는다(2026-11-20에 뺐다). 그래서 표준 A2A 클라이언트
(예: Python `a2a-sdk`)가 카드를 그대로 읽는다.

**지금 구성(2026-11-29):** 집에는 에이전트가 하나, **LG Home Agent**(id `root`, 역할 `home`)뿐이고 집 기기를 전부 맡는다.
집 밖의 운동(`workout`)·식단(`diet`)·건강(`health`) 에이전트는 클라우드에서 돌고, 기기가 필요하면 `root`에게 부탁한다.
Studio로 만든 에이전트도 Hub에서 연결되면 같은 규칙을 따른다. 시나리오 전체는 `docs/evening-scenario.md`에 있다.

## 1. Agent Card

- 카드는 `<base>/.well-known/agent-card.json`, JSON-RPC 엔드포인트는 `<base>/a2a/v1`이다
  (`supportedInterfaces[]`의 `protocolBinding: "JSONRPC"`, `protocolVersion: "1.0"`).
  LG Home Agent의 `<base>`는 `http://host:19040/plugins/a2a`, 클라우드 에이전트는 `http://host:<port>`다.
- `name`은 카드의 이름이다. Hub는 외부 에이전트를 등록할 때 `name`을 소문자 id로 바꿔 쓰므로, 클라우드 에이전트의 `name`은
  id(`workout`, `diet`, `health`)로 둔다. LG Home Agent는 플랫폼 에이전트라 `name: "LG Home Agent"`를 쓴다.
- 역할, 공간, 소유 기기, 공개 필드, 요청할 권한은 표준 `skills[].tags`로 알린다.

| 태그 | 뜻 | 예 |
|---|---|---|
| `home` \| `room` \| `external` | 역할 | `external` |
| `space:<공간>` | 맡은 공간 | `space:living_room` |
| `device:<entity id>` | 소유 기기 | `device:input_boolean.living_tv` |
| `field:<이름>` | 공개하는 상태 필드(결론만) | `field:glucose_trend` |
| `request:<entity id>` | `root`에게 제어를 부탁할 기기 | `request:input_select.living_music` |
| `context:<agent>.<field>` | 읽고 싶은 다른 에이전트의 필드 | `context:health.body_state` |
| `setting:<name>:<type>[:<provider>]` | 설치할 때 사람이 채울 설정(안내용, Studio 에이전트) | `setting:google:oauth:google` |
| `records:read` \| `records:write` | 사람이 자기 원본 기록을 읽고 쓰는 스킬(3절 `records.*`). 같은 스킬의 태그에 기록 종류를 적는다 | `records:read`, `glucose` |

```json
"skills": [{
  "id": "workout.plan",
  "name": "Workout plan",
  "description": "Adjusts today's workout from health and meal context and sets up the room",
  "tags": ["external", "field:plan_today", "field:session_state",
           "context:health.body_state", "context:health.heart_rate_zone", "context:diet.minutes_since_meal",
           "request:input_boolean.living_tv", "request:input_select.living_tv_content"],
  "inputModes": ["application/json"],
  "outputModes": ["application/json"]
}]
```

- **카드는 권한이 아니다.** `request:`·`context:` 태그는 "이런 권한을 요청한다"는 안내일 뿐이고, 실제 허용은 사람이 Hub에서
  연결할 때 승인한 권한(`request:<entity>`, `context:<agent>.<field>`)이다(4절).
- 기기의 지금 주인은 Hub(`GET /ownership`)가 정한다. Hub에 연결된 주인이 없으면 카드의 `device:` 태그를 대신 쓴다.

## 2. 전송

- 메서드는 `SendMessage`다. `message.parts[]`에 DataPart(`{"data": {...}}`)를 하나 담고, 판별자는 `data.type`이다.
  클라이언트는 `A2A-Version: 1.0` 헤더를 보낸다(Python `a2a-sdk`는 이 헤더가 없으면 v0.3 요청으로 본다).
- 헤더 `Authorization: Bearer <발신 에이전트 토큰>`: 수신자는 토큰으로 발신자를 식별한다. LG Home Agent의 토큰은
  `agents/shared.json5`에 있고, Hub에서 연결한 에이전트의 토큰은 Hub가 발급하며 `POST /tokens/verify`로 확인한다.
  payload의 `requester` 또는 `source`가 토큰 신원과 다르면 `UNAUTHORIZED`로 거절한다.
- `device.control`과 `context.*`의 응답은 동기 Task 하나다. `artifacts[0].parts[0].data`에 결과가 담기고, `status.state`는
  `TASK_STATE_COMPLETED`(수락 또는 일부만 수행된 `PARTIAL`) 또는 `TASK_STATE_REJECTED`(거절)다.
- LG Home Agent는 Task를 저장하지 않는다(`GetTask`는 항상 `-32004`, 그 밖의 메서드는 `-32601`, DataPart가 없으면 `-32602`).
  사람에게 제안하는 에이전트만 Task를 저장한다(5절).

## 3. 메시지

| type | 방향 | 요청 필드 | 결과 필드 |
|---|---|---|---|
| `context.subscribe` | 에이전트 → 필드를 가진 에이전트 | `requester, subject, fields[], request_id?` | `granted_fields, denied_fields, reason_code` |
| `context.unsubscribe` | 에이전트 → 필드를 가진 에이전트 | `requester` | |
| `context.query` | 에이전트 → 필드를 가진 에이전트 | `requester, subject, fields[], request_id?` | `values{}, granted, denied, sequence, expires_at` (만료된 값은 `null`) |
| `context.update` | 필드를 가진 에이전트 → 구독자 | `source, subject, sequence, expires_at, data{}, request_id?` | `accepted, reason_code` |
| `device.control` | 에이전트 → `root` | `request_id, requester, target, action{device?, command, value?}, reason_code?, on_behalf_of?` | `request_id, accepted, reason_code, message, results[]?, delegated_to?` |
| `user.decision` | Hub → 제안한 에이전트 | `proposal_id, decision` (`accept` \| `decline`) | `accepted, reason_code, message, results[]?` |
| `records.read` | Hub(사람 대신) → 기록을 가진 에이전트 | `kind, since?, limit?` | `records[]` (최근 것부터) |
| `records.write` | Hub(사람 대신) → 기록을 가진 에이전트 | `kind, record` | `accepted, record` |

- `command`는 `TURN_ON`, `TURN_OFF`(input_boolean), `SET`(input_select는 옵션 이름, input_number는 유한한 숫자),
  `ENERGY_SAVING`(기기 없음, 받는 에이전트의 절전 목록) 중 하나다. 형식이 맞지 않으면 `BAD_REQUEST`다.
- **여러 기기를 바꾸는 한 단계**는 기기마다 `device.control`을 하나씩 보내고, 모두 같은 `request_id`를 쓴다.
- `request_id`는 요청 하나를 끝까지 따라간다. `root`가 다른 주인에게 넘길 때는 같은 값을 쓰고, 그 요청이 일으킨 일은
  `<request_id>/<단계>`를 쓴다. 자동화 규칙이 시작한 일은 새 `request_id`를 받는다. 저녁 시나리오는
  `<run>-<HHMM>[/<단계>]`(예: `evc0ffee-1930/announce`)를 쓴다. 그래서 `/` 앞부분이 같은 기록이 한 요청의 전체 흐름이다.
- 필드 값은 결론(라벨, 분 단위 경과 시간 같은 작은 정수)만 담는다. 혈당 수치, 식사 내용, 일정 제목, GPS 같은 원본은 보내지 않는다.
- **원본 기록(`records.*`)은 그 기록의 주인인 사람에게만 간다.** 에이전트는 Hub가 그 사람 대신 `hub_key`(6절)로 보낸
  `records.read`·`records.write`에만 답하고, 다른 에이전트에게는 `FIELD_NOT_ALLOWED`로 거절한다. 에이전트끼리는 계속 결론
  필드만 주고받는다. `kind`는 카드의 `records:read`·`records:write` 스킬에 적힌 기록 종류, `since`는 그 시각 이후, `limit`은 최대 개수다.

## 4. 처리 규칙

1. **Context Sharing**
   - 발신자는 공개 필드(설정의 `provides`, 카드의 `field:` 태그)만 공개하고, 그중에서도 요청자별 ACL(설정의 `fieldAcl`,
     Hub에서 연결한 에이전트는 사람이 승인한 `context:<agent>.<field>` 권한, `GET /runtime/acl/<자기 id>`)을 통과한 필드만 보낸다.
   - 수신자는 소스별 `sequence`가 이전보다 크지 않거나 `expires_at`이 지난 업데이트를 `STALE`로 거절한다.
2. **Subscription**: 허용된 필드만 등록한다. 상태가 바뀌면 구독자마다 `granted ∩ changed` 필드만 담은 `context.update`를 보낸다.
3. **Ownership**: 기기마다 실행 담당 에이전트가 하나다. 지금은 `root`가 모든 기기의 주인이고, Hub가 기기 일부를 Studio
   에이전트에 넘기면 그 기기만 새 주인이 맡는다.
   - `root`는 자기 기기라도 Hub가 아는 지금 주인을 먼저 확인한다. 다른 주인이 있으면 넘기고(`delegated_to`), 결과는 그 주인이
     정한다. Hub가 그 기기에 연결된 주인이 없다고 하면 `NOT_OWNER`로 거절한다.
   - 소유하지 않은 기기를 제어하라는 요청은 `NOT_OWNER`로 거절한다.
   - Device Gateway도 같은 소유권으로 기기 명령을 한 번 더 확인한다(남의 기기 명령은 HTTP 403).
4. **Policy-Aware Collaboration**: `device.control`은 아래 순서로 처리한다.
   1. 요청자 ACL을 확인한다. ACL은 설정의 `requestAcl`에, Hub에서 연결한 에이전트라면 사람이 승인한 `request:<entity>` 권한을
      더한 것이다. `request:` 권한은 `home` 역할(`root`)만 인정한다. 실패하면 `UNAUTHORIZED`이고 넘기지 않는다.
   2. 값의 형식을 확인한다(3절). 실패하면 `BAD_REQUEST`이고, 잘못된 값은 기록에 남기지 않는다.
   3. 담당 에이전트를 정한다(직접 실행 또는 넘김).
   4. 정책을 확인한다. 실패하면 `SAFETY_POLICY`다. 정책은 요청자와 관계없이 적용된다. 정책은 어느 기기의 상태든 조건으로
      쓸 수 있고, `deny.values`가 있으면 그 값으로 바꾸는 SET만 막는다(예: 침실 수면 모드 중에는 거실 음악을 켜는 값만 막고
      `silent`는 허용).
   5. 실행한다.

## 5. 사람에게 제안하고 수락 받기

에이전트가 사람의 결정을 기다려야 하는 추천(예: 운동 계획 변경)은 A2A Task의 `TASK_STATE_INPUT_REQUIRED`로 표현한다.

1. 에이전트는 Task를 만들어 자기 Task 저장소에 `TASK_STATE_INPUT_REQUIRED`로 둔다. 상태 메시지에는 사람에게 보일 문장(TextPart)과
   DataPart `{"type": "user.proposal", "proposal_id", "title", "steps": [...], "request_id", "run"?, "clock"?, "expires_at"?}`를 담는다.
2. 에이전트는 자기 Hub 토큰으로 Hub의 대화함에 올린다: `POST /inbox`
   `{"text", "run"?, "clock"?, "request_id"?, "proposal": {"proposal_id", "title", "steps", "task_id", "context_id", "expires_at"?}}`.
   제안이 아닌 알림은 `proposal` 없이 `text`만 올린다. `text`는 400자 이하, 결론만 담고 원본 기록·수치·진단은 넣지 않는다.
3. 사람이 폰 앱 대화 화면에서 수락이나 거절을 누르면, Hub는 그 에이전트의 A2A 엔드포인트로 같은 Task를 이어서 보낸다:
   `SendMessage{message: {taskId, contextId, role: ROLE_USER, parts: [{data: {"type": "user.decision", "proposal_id", "decision"}}]}}`,
   `Authorization: Bearer <hub_key>`(6절).
4. 에이전트는 수락이면 필요한 `device.control`을 보내고, Task를 `TASK_STATE_COMPLETED`로 끝내며 결과 DataPart
   `{"accepted", "reason_code": "OK" | "PARTIAL" | "DECLINED", "message", "results"?}`를 돌려준다. 거절이면 아무것도 하지 않고
   `DECLINED`로 끝낸다. 만료된 제안은 Task를 `TASK_STATE_CANCELED`로 끝내고 Hub는 `EXPIRED`로 답한다.

## 6. Hub와 클라우드 에이전트의 연결

- 사람이 Agent Cloud에서 외부 에이전트를 연결(설치)하면 Hub가 그 에이전트 전용 토큰을 발급한다. 카드 주소의 호스트가
  Hub 설정 `HUB_PARTNER_HOSTS`에 있는 에이전트에는 Hub가 토큰을 직접 전달한다:
  `POST <base>/hub/connection {"agent_id", "token", "hub_key"}`. 에이전트는 `POST /tokens/verify`에 그 토큰을 보내 자기 id가
  나오면 받아들인다. 이때 사람의 화면에는 토큰이 나타나지 않는다(그 밖의 외부 에이전트는 지금처럼 토큰을 한 번만 보여 준다).
- `hub_key`는 `HMAC-SHA256(HUB_SECRET, connection_id)`다. Hub가 사람 대신 그 에이전트를 부를 때(`user.decision`, `records.*`,
  사람의 대화 = TextPart 하나의 `SendMessage`, 사람마다 같은 `contextId`) 이 값을 Bearer로 보내고,
  에이전트는 받은 값과 비교한다. 사람이 사진을 붙이면 TextPart 뒤에 파일 Part(`raw` 바이트와 `mediaType`, 최대 3개)가
  따라오고, 에이전트는 그 사진을 답을 만드는 데만 쓴다(저장·기록·전달 금지). 대화의 답은 TextPart와 결과 DataPart이고,
  DataPart에 `trace` (`[{"from", "to", "kind", "label"}]`, 에이전트 id와 한국어 라벨만, 값 없음)를 담으면 Hub가 LG Home
  Agent 대화에 그 과정을 보여 준다. 답하는 동안 LG Home Agent에게 `device.control`을 보냈다면 같은 DataPart의 `home`
  (`[{"device", "command", "value", "accepted", "reason_code"}]`, 기기 id와 값과 결과만)에 담는다. Hub는 그 답을 사람에게
  보여 준다. 폰 대화의 모든 메시지는 LG Home Agent가 먼저 받는다: LG Home Agent가 그 사람이 쓸 수 있는 에이전트들의 A2A
  카드를 읽고(Hub `GET /turns/{id}/cards`) 맞는 에이전트에게 묻는다(아래 "LG Home Agent가 직접 묻기"). 사람이 자기 기록을
  보고 싶어 할 때와, 클라우드 에이전트가 아닌 에이전트(Studio의 것, 오픈소스 에이전트)에게는 LG Home Agent가 Hub에
  부탁하고(`POST /turns/{id}/ask`) Hub가 그 사람으로서 위의 `SendMessage`를 보낸다. 그 답은 사람에게 그대로 가고, LG Home
  Agent에게는 답했는지와 `home`만 돌아간다(답 내용은 사람의 기록이 있어 넘기지 않는다). LG Home Agent가 집에서 바뀐 것을
  확인해 마지막으로 답한다. 연결을 해제하면 Hub가 `DELETE <base>/hub/connection`(Bearer `hub_key`)을 보내고 토큰은 바로 무효가 된다.
- **LG Home Agent가 직접 묻기 (클라우드 에이전트):** LG Home Agent가 `POST /turns/{id}/pass {"agent_id"}`를 보내면 Hub가 그 사람이
  쓸 수 있는 에이전트인지 확인하고, 필요하면 그 사람을 위해 연결한 뒤(`context:` 권한만), 그 에이전트 카드의 A2A 1.0
  JSON-RPC 주소(`url`)와 **이번 턴의 출입증**(`token`, `turn.`으로 시작)을 준다(`direct: true`). 출입증은 그 에이전트 한 곳,
  그 대화 턴이 열려 있는 동안만 LG Home Agent를 뜻한다. Hub 발급 토큰이 아니어서 `POST /tokens/verify`는 `active: false`이고
  Device Gateway와 다른 에이전트는 거절한다. Hub는 그 sha256만 메모리에 둔다. LG Home Agent는 자기 토큰을 다른 에이전트에게
  보내지 않는다. LG Home Agent가 `Authorization: Bearer <출입증>`으로 그 에이전트에게 `SendMessage`를 직접 보낸다: TextPart 하나
  (사람의 요청)와 사진의 파일 Part, `metadata.audience` `"home"`. 에이전트는 Hub `POST /turns/verify {"token"}`(자기 Hub 토큰으로)에
  물어 `{"active": true, "agent_id": "root", "turn_id", "wire_text"}`를 받으면 받아들인다. 출입증으로 받는 것은 이 TextPart
  대화뿐이고, 답은 LG Home Agent에게 가므로 결론과 조언만 담는다(기록의 값 없음). DataPart(`records.*`, `context.*`,
  `user.decision`)는 `UNAUTHORIZED`다. 답이 끝나면 LG Home Agent가 Hub에 무엇이 있었는지 알린다(`POST /turns/{id}/answered
  {"agent_id", "answered", "trace", "home"}`, 답 내용은 보내지 않는다). Hub는 그 `trace`를 대화 아래 과정으로 보여 주고,
  `home`을 기기 이름의 말로 돌려준다. `direct: false`이면 `reason`이 왜 물을 수 없는지 말하거나, 없으면 Hub가 그
  요청을 나른다(`POST /turns/{id}/ask`).
- Hub가 발급한 토큰은 에이전트 호출자로 인정된다: `POST /tokens/verify`, `GET /runtime/peers`, `GET /runtime/acl/<자기 id>`,
  `POST /inbox`, Collector `POST /events`.

## 7. reason_code

| code | 의미 |
|---|---|
| `OK` | 수락 및 실행 완료 |
| `PARTIAL` | 복수 동작 중 일부만 실행됨 (`results[]` 참조) |
| `UNAUTHORIZED` | 토큰 불일치, 신원 위조, 또는 요청자 ACL 위반 |
| `FIELD_NOT_ALLOWED` | 요청한 필드 일부가 공개 대상이 아님 (`denied` 참조), 또는 주인이 아닌 쪽이 원본 기록을 요청함 |
| `STALE` | sequence 역행 또는 만료 |
| `NOT_OWNER` | 담당 기기가 아님 |
| `SAFETY_POLICY` | 정책 위반 |
| `PEER_UNREACHABLE` | 상대 에이전트에 연결할 수 없음 |
| `UNKNOWN_PEER` | 보낼 상대의 주소를 모름 (설정의 `peers`에도, Hub에도 없음) |
| `EXECUTION_FAILED` | 기기 실행 실패 |
| `BAD_REQUEST` | 알 수 없는 type, 필수 필드 누락, 또는 값 형식 오류 |
| `DECLINED` | 사람이 제안을 거절함 |
| `EXPIRED` | 제안의 유효 시간이 지남 |
