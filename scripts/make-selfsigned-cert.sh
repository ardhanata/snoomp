#!/usr/bin/env bash
# Temporary self-signed certificate for nginx, until the official certificate is
# issued after the vulnerability test (VT).
#
#   sudo scripts/make-selfsigned-cert.sh 10.100.244.216 [snoomp.kemenkeu.go.id]
#
# Writes /etc/nginx/ssl/snoomp.crt and snoomp.key (key readable by root only).
# Valid for 397 days. Replace both files with the official certificate later.
set -euo pipefail

IP="${1:?usage: $0 <server-ip> [dns-name]}"
NAME="${2:-}"
DIR=/etc/nginx/ssl

SAN="IP:${IP}"
[ -n "$NAME" ] && SAN="${SAN},DNS:${NAME}"

install -d -m 755 "$DIR"
umask 077
openssl req -x509 -newkey rsa:3072 -sha256 -days 397 -nodes \
    -keyout "$DIR/snoomp.key" -out "$DIR/snoomp.crt" \
    -subj "/CN=${NAME:-$IP}" \
    -addext "subjectAltName=${SAN}" \
    -addext "keyUsage=digitalSignature,keyEncipherment" \
    -addext "extendedKeyUsage=serverAuth"
chmod 600 "$DIR/snoomp.key"
chmod 644 "$DIR/snoomp.crt"
openssl x509 -in "$DIR/snoomp.crt" -noout -subject -enddate -ext subjectAltName
