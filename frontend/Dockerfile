# Frontend image: static HTML/JS served by nginx. No build step.
FROM nginx:alpine

# Server config: disable caching of the static assets (see nginx.conf).
COPY nginx.conf /etc/nginx/conf.d/default.conf

# Replace the default site with our static files.
COPY index.html /usr/share/nginx/html/index.html
COPY app.js /usr/share/nginx/html/app.js
COPY markdown.js /usr/share/nginx/html/markdown.js

EXPOSE 80
