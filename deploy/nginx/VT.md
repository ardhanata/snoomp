# HTTPS for the vulnerability test (VT)

The VT is run against the server IP before the official certificate is issued.
Snoomp is therefore served over HTTPS with a temporary self-signed certificate,
behind nginx on the host. After VT only the two certificate files change.

Target layout on the Snoomp host:

| Port | Served by | Notes |
|---|---|---|
| 22 | sshd | restrict to admin addresses if possible |
| 80 | nginx | redirects to HTTPS |
| 443 | nginx → Snoomp (127.0.0.1:8008) | |
| 8443 | nginx → Vaultwarden (127.0.0.1:8000) | drop the block if Vaultwarden moves |

Nothing else listens on a public address.

## 1. Snoomp on localhost only

In `.env`:

```
SNOOMP_BIND_IP=127.0.0.1
TRUSTED_PROXIES=172.16.0.0/12
ALLOWED_ORIGINS=https://10.100.244.216
APP_URL=https://10.100.244.216
SNOOMP_API_DOCS=false
```

Then `docker compose up -d --build`.

## 2. Vaultwarden on localhost only

In the Vaultwarden compose file, publish the port on localhost and set its public URL:

```yaml
    ports:
      - "127.0.0.1:8000:80"
    environment:
      DOMAIN: "https://10.100.244.216:8443"
```

Then `docker compose up -d` in that folder.

## 3. Replace Apache with nginx

Apache only serves its default page on this host.

```bash
sudo systemctl disable --now apache2
sudo apt-get install -y nginx
sudo scripts/make-selfsigned-cert.sh 10.100.244.216 snoomp.kemenkeu.go.id
sudo rm -f /etc/nginx/sites-enabled/default
sudo cp deploy/nginx/snoomp-vt.conf /etc/nginx/sites-available/snoomp-vt.conf
sudo ln -sf /etc/nginx/sites-available/snoomp-vt.conf /etc/nginx/sites-enabled/snoomp-vt.conf
sudo nginx -t && sudo systemctl enable --now nginx && sudo systemctl reload nginx
```

## 4. Check

```bash
ss -tlnp | awk 'NR==1 || $4 !~ /127.0.0|\[::1\]/'          # only 22, 80, 443, 8443
curl -sI http://10.100.244.216/ | head -3                   # 301 to https
curl -skI https://10.100.244.216/ | grep -iE 'strict|content-security|x-frame|server'
curl -sk -o /dev/null -w '%{http_code}\n' 'https://10.100.244.216/%2e%2e/%2e%2e/etc/passwd'   # not 200 with file content
curl -sk -o /dev/null 'https://10.100.244.216/api/ws?token=TESTTOKEN'; sudo grep -c TESTTOKEN /var/log/nginx/access.log   # 0
```

Self-check before handing over to the VT team (OWASP ZAP baseline, from a machine with Docker):

```bash
docker run --rm -t ghcr.io/zaproxy/zaproxy:stable zap-baseline.py -t https://10.100.244.216/ -I
```

Expected remaining note: the certificate is not trusted (self-signed). It is replaced
by the official certificate after VT.

## 5. After VT: official certificate

```bash
sudo cp snoomp.kemenkeu.go.id.fullchain.pem /etc/nginx/ssl/snoomp.crt
sudo cp snoomp.kemenkeu.go.id.key           /etc/nginx/ssl/snoomp.key
sudo chmod 600 /etc/nginx/ssl/snoomp.key
sudo nginx -t && sudo systemctl reload nginx
```

and set `ALLOWED_ORIGINS` and `APP_URL` to `https://snoomp.kemenkeu.go.id` in `.env`.
