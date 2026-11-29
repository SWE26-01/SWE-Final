# AWS 배포 (ap-northeast-2)

시연 때는 노트북에서 아무것도 돌리지 않는다. 백엔드와 집(LG Home Agent, Device Gateway)은 전부 AWS에서,
화면 세 개(Agent Cloud, 폰 앱, showcase)는 Vercel에서 돈다. 로컬 `docker-compose.yml`은 개발용으로만 남는다.

```
Vercel: Agent Cloud · 폰 앱 · showcase  ──(서버 프록시, HTTPS)──┐
                                                               ▼
CloudFront (https://dxxxx.cloudfront.net, 기본 인증서)  ── 웹사이트 없음, 아래 경로 말고는 404
  /hub/*  /studio/*  /collector/*   접두어를 떼고 x-swe-edge: 1 → core
  /gateway/*                        GET /devices만 → home의 Device Gateway
  /agents/*                         Studio로 만든 에이전트의 카드(GET)와 A2A(POST)만 → runtime
        │  비밀 헤더 X-Origin-Verify + X-Swe-App
        ▼
ALB swe-alb (HTTP :80, CloudFront 주소에서만, 헤더가 맞지 않으면 403)
        ▼
ECS Fargate ARM64, 서비스 5개(각 작업 1개) ─ Cloud Map 이름 <서비스>.swe.internal
  core       hub 8400 · studio 8500 · collector 8200               (RDS PostgreSQL 16)
  home       agents(runner home 모드: LG Home Agent :19040, 제어 API :18700) · gateway 8100
  partners   workout 9101 · diet 9102 · health 9103 (Python a2a-sdk)
  ecosystem  inference-gateway 오픈소스 A2A 에이전트 8081~8085 (원본 이미지 그대로)
  runtime    runner cloud 모드: Studio로 만든 에이전트 :18700
```

모든 스크립트는 bash(macOS 기본 3.2도 됨)이고 다시 실행해도 안전하다(이름·`Project=swe` 태그로 찾아서 있으면
고친다). 비밀 값은 화면에 찍지 않고, 명령줄 인자가 아니라 권한 600 임시 파일로만 AWS CLI에 넘긴다.

## 1. 준비

- AWS CLI v2, Docker(buildx 포함, Apple Silicon이면 ARM64 이미지를 그대로 빌드), python3, git
- 레포 루트의 `.env`: `scripts/setup.sh`가 만들고 비밀 값을 채운다. `OPENROUTER_API_KEY`는 직접 넣는다.
  선택: `GOOGLE_OAUTH_CLIENT_ID`·`GOOGLE_OAUTH_CLIENT_SECRET`(없으면 건너뜀), `HUB_SIGNUP_CODE`.

### 1-1. 루트(관리자)로 한 번만: `00_bootstrap.sh`

`sw26A2Alite`에는 지금 `s3:*`만 있으므로, 계정 루트(또는 관리자)가 기본 프로필로 한 번 실행한다.

```bash
infra/aws/00_bootstrap.sh          # BOOTSTRAP_PROFILE=<이름>, DEPLOY_USER=<사용자>로 바꿀 수 있음
```

- 고객 관리형 정책 `swe-deployer`(`deploy-policy.json`, 계정 ID를 넣어서)를 만들거나 새 버전으로 바꾸고
  `sw26A2Alite`에 붙인다. 내용: ec2·ecs·ecr·elasticloadbalancing·rds·logs·servicediscovery·cloudwatch는
  ap-northeast-2에서만, SSM 파라미터는 `/swe/*`만, cloudfront, Cloud Map이 쓰는 route53 일부, servicequotas,
  `iam:GetRole/ListRoles`, `iam:PassRole`은 `swe-*` 역할을 ecs-tasks에만, RDS·SSM을 통한 AWS 관리형 KMS 키 사용.
- 역할 `swe-ecs-execution`(이미지 pull, 로그, `/swe/*` 파라미터 읽기)과 `swe-ecs-task`(ECS Exec)를 만든다.
- ECS·ELB·RDS 서비스 연결 역할이 없으면 만든다.
- 루트 콘솔에서 권장: 월 $30~50 예산 알림, **CloudFront "Response timeout per origin" 할당량을 180초로 증가 요청**
  (Service Quotas → CloudFront, us-east-1). 기본 최대 60초라 60초를 넘는 대화는 504가 된다. 승인되면
  `render_edge.py`의 `ORIGIN_READ_TIMEOUT`을 180으로 바꾸고 `60_edge.sh`를 다시 실행한다. 쿼터 코드 찾기:
  `aws service-quotas list-service-quotas --service-code cloudfront --region us-east-1 --query "Quotas[?contains(QuotaName, 'timeout')]"`

### 1-2. 배포 사용자 프로필 (사용자가 직접, 비밀 키는 스크립트가 다루지 않음)

```bash
aws configure --profile sw26a2a      # sw26A2Alite의 액세스 키, region ap-northeast-2, output json
export AWS_PROFILE=sw26a2a           # 00 말고 모든 스크립트가 이것을 요구한다
```

## 2. 처음 배포 (순서대로)

| 순서 | 명령 | 하는 일 | 시간 |
|---|---|---|---|
| 1 | `infra/aws/10_network.sh` | VPC 10.42.0.0/16(DNS 켬), IGW, 퍼블릭 서브넷 2a·2c(공인 IP 자동, NAT 없음), 라우팅, 보안 그룹, Cloud Map `swe.internal` | 1분 |
| 2 | `infra/aws/20_secrets.sh` | `.env` → SSM SecureString `/swe/env/<이름>`(빈 값·`127.0.0.1` 주소·`change-me` 자리표시자·`CLOUD_URL`은 건너뜀), `/swe/edge/origin_verify`(무작위, 없을 때만). `--prune`: `.env`에 없는 파라미터 삭제, `--rotate-edge`: 오리진 비밀 교체 | 1분 |
| 3 | `infra/aws/30_data.sh` | RDS PostgreSQL 16 `swe-db`(db.t4g.micro, 20GB gp3, 단일 AZ, 비공개, 암호화, 사용자 `ambient`, 비밀번호는 SSM의 `POSTGRES_PASSWORD`). Hub·Studio·Collector가 시작할 때 자기 DB를 만든다 | 약 10분 |
| 4 | `infra/aws/40_registry.sh` | ECR `swe/services`·`swe/agents`·`swe/partners`(최근 10개만 보관) | 1분 |
| 5 | `infra/aws/50_cluster.sh` | ECS 클러스터 `swe`(Container Insights 끔), 로그 그룹 `/swe/<서비스>`(7일), Cloud Map 서비스 5개 | 1분 |
| 6 | `infra/aws/60_edge.sh` | 대상 그룹·ALB·규칙, CloudFront Function 2개, 캐시 정책 `swe-api`, 배포판. 주소를 SSM `/swe/edge/cloud_url`에 쓰고 출력 | 2분 + CloudFront 반영 5~15분 |
| 7 | `infra/aws/build_push.sh` | 이미지 3개를 linux/arm64로 빌드해 `<git sha>`와 `latest` 태그로 push | 5~15분 |
| 8 | `infra/aws/deploy.sh` | 작업 정의 등록, 서비스 생성/갱신, 안정될 때까지 대기. `--extra browser`: 브라우저 에이전트 포함, 서비스 이름을 주면 그것만 | 5~10분 |
| 9 | `infra/aws/smoke.sh` | 바깥에서 CloudFront로만 확인(아래) | 1분 |

그다음 Vercel 환경 변수를 넣고(3장), 시연 계정·에이전트를 준비한다(`scripts/demo_seed.sh --base <CLOUD_URL>`이
있으면 그것으로).

`smoke.sh`가 보는 것: `/hub/health`·`/studio/health`·`/collector/health` 200, `/hub/audit` 404(경계 허용 목록),
`/`와 그 밖의 경로 404, 토큰 없는 `/gateway/devices` 401/403, 다른 Gateway 경로·메서드 404, 없는 에이전트 카드 404,
runtime 제어 경로 404, ALB에 직접 연결 불가, 서비스마다 작업 1개 실행 중. `.env`에 `DASHBOARD_TOKEN`이 있으면 집의
기기 수와 LG Home Agent 상태도 본다.

## 3. Vercel 프로젝트 (화면 세 개)

각 프로젝트(`web/apps/cloud`, `web/apps/home`, `web/apps/showcase`)를 `vercel --prod`로 배포하고, Settings →
Environment Variables에 넣는다. 변수 이름과 의미는 `web/README.md`가 기준이다.

| 변수 | 값 | cloud | home | showcase |
|---|---|---|---|---|
| `HUB_URL` | `<CLOUD_URL>/hub` | ✓ | ✓ | ✓ |
| `STUDIO_URL` | `<CLOUD_URL>/studio` | ✓ | ✓ | |
| `COLLECTOR_URL` | `<CLOUD_URL>/collector` | ✓ | ✓ | ✓ |
| `GATEWAY_URL` | `<CLOUD_URL>/gateway` | ✓ | ✓ | ✓ |
| `DASHBOARD_TOKEN` | `.env`의 값 (서버에서만 읽음) | ✓ | ✓ | ✓ |
| `SESSION_COOKIE_SECURE` | `true` | ✓ | ✓ | ✓ |
| `CLOUD_APP_URL` / `HOME_APP_URL` / `SHOWCASE_APP_URL` | 각 Vercel 프로젝트 주소 | ✓ | ✓ | ✓ |
| `GOOGLE_OAUTH_REDIRECT_URI` | `https://<cloud 프로젝트>/api/oauth/google/callback` (쓸 때만) | ✓ | | |

`<CLOUD_URL>`은 `60_edge.sh`가 출력한 주소(`aws ssm get-parameter --name /swe/edge/cloud_url`). 화면은 서비스
토큰을 브라우저에 주지 않고 서버 프록시로만 부른다. CloudFront를 거친 요청에는 `x-swe-edge: 1`이 붙어서 Hub·
Collector(·Studio)가 공개 경로만 허용한다(`services/common/edge.py`).

## 4. 서비스별 설정 (`services.json`, `render_taskdefs.py`)

| 서비스 | 크기 | 컨테이너와 주요 환경 변수 |
|---|---|---|
| core | 0.5 vCPU / 2 GB | hub: `POSTGRES_HOST=<RDS>`, `HUB_AGENTS_HOST=home.swe.internal`, `HUB_COLLECTOR_URL=http://127.0.0.1:8200`, `HUB_LAUNCHER_URL=http://runtime.swe.internal:18700`, `HUB_HOME_RUNNER_URL=http://home.swe.internal:18700`, `HUB_PARTNER_HOSTS=partners.swe.internal`, `HUB_DISCOVER_HOSTS=partners.swe.internal,ecosystem.swe.internal,runtime.swe.internal` · studio: `STUDIO_HUB_URL=http://127.0.0.1:8400`, `STUDIO_GENERATED_DIR=/tmp/generated` · collector: `AGENTS_HOST=home.swe.internal`, `COLLECTOR_HUB_URL=http://127.0.0.1:8400` |
| home | 0.25 vCPU / 1 GB | agents(`swe/agents`): `RUNNER_MODE=home`, `AGENT_HUB_URL=http://core.swe.internal:8400`, `EVENT_COLLECTOR_URL=http://core.swe.internal:8200`, `DEVICE_GATEWAY_URL=http://127.0.0.1:8100` · gateway(`swe/services`): `GATEWAY_HUB_URL=http://core.swe.internal:8400` |
| partners | 0.25 vCPU / 1 GB | `PUBLIC_URL=http://partners.swe.internal:910x`, `HUB_URL`·`COLLECTOR_URL`=core, `ROOT_URL=http://home.swe.internal:19040/plugins/a2a`, `WORKOUT/DIET/HEALTH_URL` |
| ecosystem | 0.25 vCPU / 1 GB (`--extra browser`면 0.5 / 2 GB) | google-calendar(모의 모드)·n8n·documentation·mock(·browser, lightpanda 엔진). `A2A_AGENT_URL=http://ecosystem.swe.internal:<포트>/a2a`, OpenRouter |
| runtime | 0.25 vCPU / 1 GB | runner(`swe/agents`): `RUNNER_MODE=cloud`, `PUBLIC_BASE_URL=<CLOUD_URL>`, `AGENT_HUB_URL`·`EVENT_COLLECTOR_URL`=core, `ROOT_AGENT_URL=http://home.swe.internal:19040/plugins/a2a` |

비밀: core와 home은 SSM `/swe/env/*` 전부(home은 `POSTGRES_PASSWORD`·`HUB_SECRET` 등 제외), partners는
`SCENARIO_TOKEN`·`OPENROUTER_API_KEY`·`PARTNER_LLM(_MODEL)`만, runtime은 `RUNTIME_TOKEN`·`OPENROUTER_API_KEY`·
`AGENT_MODEL`·`GOOGLE_OAUTH_*`(있을 때)만, ecosystem은 OpenRouter 키(`A2A_AGENT_CLIENT_API_KEY`)만 받는다.

ecosystem 메모: 다섯 이미지 모두 linux/arm64를 제공한다(ghcr.io 매니페스트 확인, 2026-11-29). 이 에이전트들의
ADK는 모델 이름에서 첫 번째 `/` 앞을 떼므로 `A2A_AGENT_CLIENT_MODEL=openai/anthropic/claude-haiku-5.5`로 넣는다.
기본으로 켜진 텔레메트리는 같은 작업 안에서 Prometheus 포트가 겹치므로 끈다.

배포 설정: 서비스마다 작업 1개, 최소 0% / 최대 100%(이전 작업을 멈추고 새로 시작, 잠깐 끊김), 배포 회로 차단기와
자동 롤백, ECS Exec 켬, 공인 IP(NAT 없음).

## 5. 평소 운영

```bash
infra/aws/stop.sh            # 서비스 0개, RDS 정지 (ALB·CloudFront는 유지: 주소가 503을 돌려줌)
infra/aws/stop.sh --edge     # + ALB 삭제 (월 약 $20 절약). start.sh가 다시 만들고 CloudFront를 새 ALB로 고침
infra/aws/start.sh           # RDS 시작 → (필요하면 60_edge.sh) → 서비스마다 작업 1개
infra/aws/deploy.sh home     # 코드 바꾼 뒤: build_push.sh → deploy.sh [서비스...]
aws logs tail /swe/core --follow --since 10m
aws ecs execute-command --cluster swe --task <작업 ID> --container hub --interactive --command /bin/sh
infra/aws/destroy.sh         # 전부 삭제(계정 ID 입력 확인, DB 스냅샷 없음). IAM 정책·역할은 루트가 지움
```

- RDS는 멈춰 두어도 **7일 뒤 스스로 다시 켜진다.** 시연이 없는 주에는 `stop.sh`를 한 번 더 실행한다.
- 집(home)이 다시 시작되면 가상 기기는 처음 상태로 돌아간다(로컬과 같음).
- 선택: `.github/workflows/deploy.yml`(수동 실행, GitHub OIDC 역할 `swe-github-deploy`): 역할은 따로 만들어야 한다(파일 머리말 참고).

## 6. 비용 (추정, 2026-11 서울 요금 기준; 실제는 AWS Pricing Calculator로 확인)

| 항목 | 상시 가동 / 월 |
|---|---|
| Fargate ARM64: core 0.5/2 + home·partners·ecosystem·runtime 각 0.25/1 | 약 $59 (browser 포함 시 +$10) |
| 공인 IPv4 7개 (작업 5 + ALB 2) | 약 $26 |
| ALB (시간 요금 + LCU) | 약 $19 |
| RDS db.t4g.micro + 20 GB gp3 | 약 $21 |
| CloudFront·CloudWatch Logs·ECR·Cloud Map·SSM | 약 $3~5 |
| **합계** | **약 $125~130** |

- 시연 때만 켜기(`stop.sh`, ALB 유지): 약 $30/월 + 켜 둔 시간당 약 $0.13 (40시간이면 약 $5) → **약 $35**
- `stop.sh --edge`까지: 약 $6~8/월 + 켜 둔 시간
- 이전 추정($90~100)보다 큰 이유: 집(home), Studio 에이전트(runtime), 오픈소스 에이전트(ecosystem)까지 AWS로 옮겨서
  서비스가 5개가 됐다. 줄이려면 ecosystem을 시연 때만 `deploy.sh ecosystem`으로 띄우고 평소에는
  `aws ecs update-service --cluster swe --service ecosystem --desired-count 0`.

## 7. 보안 메모

- 밖에서 닿는 것은 CloudFront뿐이다. ALB 보안 그룹은 CloudFront 관리형 접두사 목록(origin-facing)만 받고, ALB
  규칙은 CloudFront가 붙이는 비밀 헤더 `X-Origin-Verify`(SSM `/swe/edge/origin_verify`)가 있어야 전달한다.
- CloudFront → ALB 구간은 HTTP다(자체 도메인·인증서가 없어서). AWS 망 안이지만 암호화되지 않으므로, 도메인이 생기면
  ALB에 ACM 인증서를 달고 `OriginProtocolPolicy`를 `https-only`로 바꾸거나 CloudFront VPC 오리진을 쓴다.
- CloudFront Function `swe-edge`가 경로를 먼저 거른다: Gateway는 `GET /devices`만, runtime은 카드 GET과 A2A POST만.
  `/docs`·`/audit` 같은 서비스 내부 경로는 각 서비스의 경계 허용 목록(`x-swe-edge`)이 막는다.
- 서드파티 이미지(ecosystem)는 별도 보안 그룹 `swe-eco`로 core에서 오는 연결만 받고, 다른 작업에는 연결하지 못한다.
- 모든 비밀은 SSM SecureString이고 ECS가 작업 시작 때 주입한다. 스크립트는 값을 출력하지 않는다.

## 8. 문제 해결

| 증상 | 확인 |
|---|---|
| CloudFront 403 `forbidden` | ALB 기본 응답: 비밀 헤더가 안 맞음. `--rotate-edge` 뒤라면 `60_edge.sh`를 실행하고 CloudFront 반영(5~15분)을 기다린다 |
| 503 | 대상 그룹에 건강한 작업이 없음: `aws ecs describe-services --cluster swe --services core --query 'services[0].events[:5]'`, 로그 `/swe/<서비스>` |
| 502 | ALB가 없음(`stop.sh --edge` 뒤) → `start.sh`, 또는 작업이 응답 중 끊김 |
| 504 (60초) | CloudFront 오리진 타임아웃. 긴 대화는 할당량 180초 요청(1-1) 후 `ORIGIN_READ_TIMEOUT` 변경 |
| 작업이 계속 재시작 | 컨테이너 헬스 체크·필수 비밀 누락(`ResourceInitializationError: unable to pull secrets`) → `20_secrets.sh` 후 `deploy.sh` |
| `deploy.sh`: no image | `build_push.sh` 먼저, 또는 `TAG=<태그> infra/aws/deploy.sh` |
| 회로 차단기가 롤백함 | 새 작업이 헬스 체크를 통과하지 못함: 로그 확인 후 고쳐서 다시 배포 |
| 파트너가 `ready:false` | Agent Cloud에서 다시 연결(토큰 전달)하거나 시연 준비 스크립트 재실행 |
| Studio 에이전트 카드가 안 보임 | runtime의 `PUBLIC_BASE_URL`이 CloudFront 주소인지, `/agents/<id>/.well-known/agent-card.json` 200인지 |
| 비용이 예상보다 큼 | RDS가 7일 뒤 자동 시작됐는지, 공인 IP·ALB가 남아 있는지 |

## 9. 파일

`00_bootstrap.sh`(루트 1회) · `lib.sh`(공통 함수) · `10_network.sh` · `20_secrets.sh` · `30_data.sh` · `40_registry.sh` ·
`50_cluster.sh` · `60_edge.sh` · `build_push.sh` · `deploy.sh` · `smoke.sh` · `start.sh` · `stop.sh` · `destroy.sh` ·
`deploy-policy.json`(배포 정책, 계정 ID는 00이 채움) · `services.json`(ECS 서비스 정의) · `render_taskdefs.py`(→ ECS 요청) ·
`render_edge.py`(대상 그룹·ALB 규칙·CloudFront 배치, 한 곳) · `edge/edge.js`·`edge/not-found.js`(CloudFront Function).
`render_*.py`는 표준 라이브러리만 쓰고 AWS를 호출하지 않는다.
