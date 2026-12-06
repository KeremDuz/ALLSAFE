# Laboratory Postfix: accepts mail for lab.allsafe.test only, hands every message to the
# ALLSAFE email worker (content filter), and relays scanned mail only to Mailpit.
FROM debian:trixie-slim
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends postfix ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY main.cf /etc/postfix/main.cf
COPY master.cf.append /tmp/master.cf.append
RUN cat /tmp/master.cf.append >> /etc/postfix/master.cf \
    && postconf -F '*/*/chroot = n' \
    && postfix check
EXPOSE 25
CMD ["postfix", "start-fg"]
