FROM node:22-bookworm-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
ENV NEXT_TELEMETRY_DISABLED=1 NEXT_PUBLIC_GVAP_MODE=local NEXT_PUBLIC_GVAP_API=http://127.0.0.1:8000
CMD ["npm", "run", "dev", "--", "--hostname", "0.0.0.0"]
