FROM node:22-alpine AS build
WORKDIR /srv
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY index.html styles.css vite.config.js ./
COPY src/ src/
RUN npm run build

FROM nginx:stable-alpine
RUN apk add --no-cache openssl
COPY --from=build /srv/dist/ /usr/share/nginx/html/
COPY deploy/nginx.conf /etc/nginx/conf.d/default.conf
COPY deploy/tls.sh /docker-entrypoint.d/40-tls.sh
RUN sed -i 's/\r$//' /docker-entrypoint.d/40-tls.sh && chmod +x /docker-entrypoint.d/40-tls.sh
