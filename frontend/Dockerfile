# Stage 1: Build Vite React application
FROM node:20-alpine AS build

WORKDIR /app

COPY package*.json ./
RUN npm install

COPY . .

# Vite bakes VITE_* env vars in at build time, not runtime -- so the backend
# URL must be known before this build step. Passed via --build-arg from the
# deployment script, after the backend Container App is already provisioned.
ARG VITE_API_URL=http://localhost:8000
ENV VITE_API_URL=$VITE_API_URL

RUN npm run build

# Stage 2: Serve production assets via Nginx
FROM nginx:alpine

# Copy custom nginx configuration for SPA routing and static files
COPY nginx.conf /etc/nginx/conf.d/default.conf

# Copy build artifacts to nginx public directory
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 80

CMD ["nginx", "-g", "daemon off;"]
