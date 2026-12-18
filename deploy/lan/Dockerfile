FROM caddy:2.11.9-alpine
# Strip the binary's low-port file capability. We only listen on 8443.
RUN cp /usr/bin/caddy /usr/bin/caddy.unprivileged && mv /usr/bin/caddy.unprivileged /usr/bin/caddy
USER 10002:10002
RUN caddy version
