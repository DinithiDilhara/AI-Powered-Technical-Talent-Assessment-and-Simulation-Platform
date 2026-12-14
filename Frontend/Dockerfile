
FROM node:22-alpine

WORKDIR /app

COPY package*.json ./

RUN apk upgrade --no-cache \
    && npm ci \
    && npm cache clean --force \
    && rm -rf /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/corepack /opt/yarn-v${YARN_VERSION} \
    && rm -f /usr/local/bin/npm /usr/local/bin/npx /usr/local/bin/corepack /usr/local/bin/yarn /usr/local/bin/yarnpkg

COPY . .

EXPOSE 5173

# Package-manager tooling is unnecessary at runtime; invoke the same Vite server directly.
CMD ["node", "node_modules/vite/bin/vite.js", "--host", "0.0.0.0"]
