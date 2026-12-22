FROM node:22-alpine AS build
WORKDIR /app
COPY tool_sim/tool_sim/package*.json ./
RUN npm ci
COPY tool_sim/tool_sim/ ./
ENV VUE_APP_API_BASE_URL=/backend
RUN npm run build
FROM nginx:stable-alpine
COPY deploy/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
