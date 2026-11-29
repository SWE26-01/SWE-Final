# web: the screens

A [shadcn/ui](https://ui.shadcn.com) monorepo (Turborepo + npm workspaces, Next.js 16, Tailwind 4).

| Path | What | Local address |
|---|---|---|
| `apps/cloud` | **Agent Cloud**: home, catalog (`/explore`), my agents, Studio, the evening scenario (`/scenario`), login | http://127.0.0.1:3000 |
| `apps/home` | **Smart home app** (basePath `/home`): the agents' conversation (대화, accept proposals), spaces, devices, external agents, activity, profile. `?screen=chat&follow=1` opens the conversation and follows new proposals | http://127.0.0.1:3001/home |
| `apps/showcase` | **Showcase** (basePath `/showcase`): the presentation page — agents, Cloud, floor plan and the phone app in a frame, live from the services once someone is logged in, with a QR code of the phone app | http://127.0.0.1:3002/showcase |
| `packages/ui` | shadcn/ui components and the theme (`src/styles/globals.css`) | |
| `packages/core` | what the apps share: the server-side proxy and its allowlist (`proxy.ts`, `handlers.ts`), login sessions (`session.ts`, `gate.ts`), API hooks (`api.ts`), the apps' addresses (`links.ts`), labels, icons, the scenario clock, the agent sheet, the inbox chat, login form, cards | |

Every app talks to the services only through its own server-side proxy (`app/api/[service]/[...path]`):
the person's login session (an httpOnly cookie) goes to the Agent Hub and Studio; the Collector and
Gateway are read with `DASHBOARD_TOKEN` after the session is checked. Device commands, posting to the
inbox, `tokens/verify` and agent registration are not reachable from here. The showcase's proxy is GET
only. Google sign-ins come back to Agent Cloud's own `/api/oauth/google/callback`, which hands the code
to the Hub server to server.

```bash
npm install
npm run dev              # every app (turbo); services from ../docker-compose.yml on 127.0.0.1
npm run build
npm test                 # @workspace/core: proxy allowlist, labels, scenario clock, links, gate, settings (node --test)
npx shadcn@latest add <component>   # run inside apps/cloud or apps/home; it lands in packages/ui
```

## Server environment

Read on the server at request time (never baked into a build), so one build serves every environment:

| Variable | Used by | Meaning (default) |
|---|---|---|
| `HUB_URL`, `STUDIO_URL`, `COLLECTOR_URL`, `GATEWAY_URL` | all | the services (127.0.0.1:8400/8500/8200/8100). Behind CloudFront: `https://<cf>/hub`, `/studio`, `/collector`, `/gateway` |
| `DASHBOARD_TOKEN` | all | read-only token for the Collector and Gateway |
| `SESSION_COOKIE_SECURE` | all | `true` on HTTPS (Vercel, CloudFront) |
| `CLOUD_APP_URL`, `HOME_APP_URL`, `SHOWCASE_APP_URL` | all | the other apps' addresses for links (`/`, `/home`, `/showcase` on one host; under `next dev`: the local ports above) |
| `HOME_APP_PUBLIC_URL` | showcase | the phone app's public address for the QR code (else `HOME_APP_URL`, on the request's host when relative) |
| `HOME_APP_ORIGIN` | showcase, **build time** | the phone app's origin. When set, the showcase serves the phone app at `/home` on its own host (an external rewrite), so the phone frame is same-origin and one login works for both; when not, the frame opens `HOME_APP_URL` |

Locally, `npm run dev` needs no variables if you open everything on `127.0.0.1` (the cookie is per host).
Add `HOME_APP_ORIGIN=http://127.0.0.1:3001` when starting the showcase to get the same-origin phone frame.

## Docker

`web/Dockerfile` builds the three apps into one image (build argument `HOME_APP_ORIGIN`);
`docker-compose.yml` runs it as `cloud-web` (:3000), `home-web` (:3001) and `showcase-web` (:3002) and
builds the showcase with `HOME_APP_ORIGIN=http://home-web:3001`.

## Vercel 배포

화면 세 개는 각각 Vercel 프로젝트로 배포한다. 백엔드는 AWS CloudFront 한 도메인(`https://<cf>`)이다. 각 앱의
`vercel.json`이 npm 워크스페이스를 `web/`에서 설치하고(`cd ../.. && npm ci`), 빌드는 앱의 `next build`다.

| 프로젝트(예) | Root Directory | 열리는 주소 |
|---|---|---|
| `swe-agent-cloud` | `apps/cloud` | `https://<cloud>.vercel.app/` |
| `swe-phone-app` | `apps/home` | `https://<phone>.vercel.app/home` (`/` → `/home`) |
| `swe-showcase` | `apps/showcase` | `https://<showcase>.vercel.app/showcase` (`/` → `/showcase`) |

Root Directory는 `web/`에서 CLI로 배포할 때 기준이다(Git 연동이면 `web/apps/cloud`처럼 레포 기준). Framework는 Next.js,
"Include files outside the root directory"는 켠 상태(기본값)로 둔다. 모든 명령은 `web/`에서 실행한다(Vercel CLI는 모노레포 루트에서).

```bash
cd web
npx vercel@latest login
# 프로젝트마다 한 번: 만들고 연결한 뒤, Settings → Build and Deployment → Root Directory를 위 표대로 맞춘다
npx vercel@latest link --yes --project swe-phone-app
# 환경 변수 (프로젝트마다, Production)
printf '%s' 'https://<cf>/hub' | npx vercel@latest env add HUB_URL production --project swe-phone-app
# ... 아래 표의 변수 전부
npx vercel@latest deploy --prod --project swe-phone-app
```

배포 순서: 폰 앱 → showcase(`HOME_APP_ORIGIN`에 폰 앱 주소가 필요, 빌드 때 읽음) → Agent Cloud → 주소가 정해지면 세 프로젝트의
`*_APP_URL`을 채우고 다시 `deploy --prod`(Vercel 환경 변수는 다음 배포부터 적용).

| 변수 | Agent Cloud | 폰 앱 | showcase |
|---|---|---|---|
| `HUB_URL` | `https://<cf>/hub` | 같음 | 같음 |
| `STUDIO_URL` | `https://<cf>/studio` | 같음 | 같음 |
| `COLLECTOR_URL` | `https://<cf>/collector` | 같음 | 같음 |
| `GATEWAY_URL` | `https://<cf>/gateway` | 같음 | 같음 |
| `DASHBOARD_TOKEN` | `.env`의 값 | 같음 | 같음 |
| `SESSION_COOKIE_SECURE` | `true` | `true` | `true` |
| `CLOUD_APP_URL` | `https://<cloud>.vercel.app` | 같음 | 같음 |
| `HOME_APP_URL` | `https://<phone>.vercel.app/home` | 같음 | 같음 |
| `SHOWCASE_APP_URL` | `https://<showcase>.vercel.app/showcase` | 같음 | 같음 |
| `HOME_APP_ORIGIN` | — | — | `https://<phone>.vercel.app` (빌드 때) |
| `HOME_APP_PUBLIC_URL` | — | — | `https://<phone>.vercel.app/home` (QR 코드) |

앱마다 도메인이 달라서 로그인도 앱마다 따로다(쿠키는 도메인별). showcase는 `/home`을 폰 앱으로 프록시하므로 showcase의 폰
프레임에서 한 번 로그인하면 showcase의 실시간 화면도 같은 로그인을 쓴다.

**Google 계정 연결(OAuth):** Google Cloud 콘솔의 OAuth 클라이언트(웹 애플리케이션)에 승인된 리디렉션 URI로
`https://<cloud>.vercel.app/api/oauth/google/callback`(로컬은 `http://127.0.0.1:3000/api/oauth/google/callback`)을 넣고,
Hub의 `GOOGLE_OAUTH_REDIRECT_URI`도 같은 값으로 둔다. 폰 앱에서 시작한 연결도 Agent Cloud로 돌아온다.
