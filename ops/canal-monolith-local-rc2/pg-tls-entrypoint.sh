#!/bin/sh
set -eu
umask 077

SRC_DIR=/run/tls-src
DST_DIR=/tmp/pg-tls

mkdir -m 0700 -p "$DST_DIR"
install -m 0644 "$SRC_DIR/ca.crt" "$DST_DIR/ca.crt"
install -m 0644 "$SRC_DIR/server.crt" "$DST_DIR/server.crt"
install -m 0600 "$SRC_DIR/server.key" "$DST_DIR/server.key"

if [ "$(id -u)" -eq 0 ]; then
  chown postgres:postgres "$DST_DIR" "$DST_DIR/ca.crt" "$DST_DIR/server.crt" "$DST_DIR/server.key"
fi

if [ -x /usr/local/bin/docker-entrypoint.sh ]; then
  ENTRYPOINT=/usr/local/bin/docker-entrypoint.sh
elif [ -x /docker-entrypoint.sh ]; then
  ENTRYPOINT=/docker-entrypoint.sh
else
  ENTRYPOINT=docker-entrypoint.sh
fi

exec "$ENTRYPOINT" postgres \
  -c ssl=on \
  -c ssl_cert_file="$DST_DIR/server.crt" \
  -c ssl_key_file="$DST_DIR/server.key" \
  -c ssl_ca_file="$DST_DIR/ca.crt" \
  -c max_connections=100
