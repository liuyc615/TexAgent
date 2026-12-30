#!/bin/sh
set -eu
cd /etc/texagent/tls
if [ ! -f fullchain.pem ] && [ ! -f privkey.pem ]; then
    umask 077
    openssl req -x509 -newkey rsa:2048 -nodes -days 365 -subj /CN=localhost \
        -addext 'subjectAltName=DNS:localhost,IP:127.0.0.1' \
        -keyout privkey.pem -out fullchain.pem
fi
nginx -t
