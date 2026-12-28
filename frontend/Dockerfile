# Frontend image: static HTML/JS served by nginx. No build step.
FROM nginx:alpine

# Server config: disables caching and serves /config.js (see nginx.conf). Installed
# as a template so the image's entrypoint substitutes ${BACKEND_PORT} at startup.
ENV BACKEND_PORT=3000
COPY nginx.conf /etc/nginx/templates/default.conf.template

# Replace the default site with our static files.
COPY index.html /usr/share/nginx/html/index.html
COPY app.js /usr/share/nginx/html/app.js
COPY markdown.js /usr/share/nginx/html/markdown.js

# Brand/icon assets: favicons, apple-touch icon, and the header + empty-state
# logo. (The 2.3 MB brand-src.png and make_icons.py build script are source-only
# and intentionally not served.)
COPY favicon-16.png favicon-32.png favicon-48.png apple-touch-icon.png logo-64.png /usr/share/nginx/html/

EXPOSE 80
