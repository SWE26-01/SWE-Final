# The three screens in one image, each a Next.js standalone server: Agent Cloud (apps/cloud, at /),
# the smart home app (apps/home, under /home) and the showcase (apps/showcase, under /showcase).
# docker-compose.yml runs it three times (cloud-web :3000, home-web :3001, showcase-web :3002).
FROM node:24-slim AS build
WORKDIR /web
COPY package.json package-lock.json ./
COPY apps/cloud/package.json apps/cloud/
COPY apps/home/package.json apps/home/
COPY apps/showcase/package.json apps/showcase/
COPY packages/ui/package.json packages/ui/
COPY packages/core/package.json packages/core/
COPY packages/eslint-config/package.json packages/eslint-config/
COPY packages/typescript-config/package.json packages/typescript-config/
RUN npm ci --no-audit --no-fund
COPY . .
ENV NEXT_TELEMETRY_DISABLED=1
# The showcase serves the phone app on its own host (/home -> HOME_APP_ORIGIN), fixed at build time
# (docker-compose.yml: http://home-web:3001). Empty: no rewrite, the phone frame uses HOME_APP_URL.
ARG HOME_APP_ORIGIN=""
RUN npx turbo run build --filter=cloud --filter=home --filter=showcase

FROM node:24-slim
WORKDIR /srv
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 HOSTNAME=0.0.0.0
COPY --from=build /web/apps/cloud/.next/standalone ./cloud
COPY --from=build /web/apps/cloud/.next/static ./cloud/apps/cloud/.next/static
COPY --from=build /web/apps/home/.next/standalone ./home
COPY --from=build /web/apps/home/.next/static ./home/apps/home/.next/static
COPY --from=build /web/apps/showcase/.next/standalone ./showcase
COPY --from=build /web/apps/showcase/.next/static ./showcase/apps/showcase/.next/static
COPY --from=build /web/apps/showcase/public ./showcase/apps/showcase/public
EXPOSE 3000 3001 3002
CMD ["node", "cloud/apps/cloud/server.js"]
