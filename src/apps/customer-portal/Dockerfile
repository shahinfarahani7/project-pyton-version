ARG NODE_RUNTIME_IMAGE
ARG NGINX_RUNTIME_IMAGE
FROM ${NODE_RUNTIME_IMAGE} AS build
WORKDIR /app
COPY package.json package-lock.json ./
COPY src/apps/customer-portal/package.json ./src/apps/customer-portal/
COPY src/apps/operations-portal/package.json ./src/apps/operations-portal/
RUN npm ci
COPY generated/typescript ./generated/typescript
COPY src/apps/shared ./src/apps/shared
COPY src/shared/task-types ./src/shared/task-types
COPY src/apps/customer-portal ./src/apps/customer-portal
ARG VITE_API_BASE_URL=
ARG VITE_TELEMETRY_ENABLED=false
ARG VITE_OPERATIONS_PORTAL_URL=
ENV VITE_API_BASE_URL=${VITE_API_BASE_URL}
ENV VITE_TELEMETRY_ENABLED=${VITE_TELEMETRY_ENABLED}
ENV VITE_OPERATIONS_PORTAL_URL=${VITE_OPERATIONS_PORTAL_URL}
RUN npm run build -w @edgemint/customer-portal

FROM ${NGINX_RUNTIME_IMAGE}
COPY src/apps/customer-portal/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/src/apps/customer-portal/dist /usr/share/nginx/html
EXPOSE 80
HEALTHCHECK CMD wget -qO- http://127.0.0.1/healthz >/dev/null || exit 1
