#!/usr/bin/env bash
set -euo pipefail
umask 077

bundle=$(realpath "$1")
release=$2
[[ "$release" =~ ^[0-9A-Za-z][0-9A-Za-z-]{1,63}$ ]]
base=/opt/caiwei-app
target="$base/releases/$release"
site=/var/lib/caiwei-site/current
config=/etc/caddy/Caddyfile
fragment=/etc/caddy/caiwei-account.caddy
unit=/etc/systemd/system/caiwei-account.service
envfile=/etc/caiwei-account/environment

test -s "$envfile"
test -d "$site"
test ! -e "$target"
install -d -m 0755 "$base/releases" "$target"
tar -xzf "$bundle" -C "$target" --no-same-owner --no-same-permissions
chmod -R a+rX "$target"
paper4=0
if [[ -f "$target/data/working/pilots/0625_p4/bank.sqlite" ]]; then paper4=1; fi
physics_a2_paper4=0
if [[ -f "$target/data/working/pilots/9702_p4/bank.sqlite" ]]; then
    physics_a2_paper4=1
    test -f "$site/pages/physics-a2-paper-4.html"
fi
maths=0
if [[ -f "$target/data/working/pilots/9709_p1/bank.sqlite" || -f "$target/data/working/pilots/9709_p3/bank.sqlite" ]]; then
    maths=1
    for paper in 1 3; do
        test -f "$target/data/working/pilots/9709_p$paper/bank.sqlite"
        test -f "$site/pages/maths-as-paper-$paper.html"
    done
fi
maths_paper4=0
if [[ -f "$target/data/working/pilots/9709_p4/bank.sqlite" ]]; then
    maths_paper4=1
    test -f "$site/pages/maths-as-paper-4.html"
fi
id caiwei-account >/dev/null 2>&1 || useradd --system --user-group --home-dir /var/lib/caiwei-account --shell /usr/sbin/nologin caiwei-account
install -d -m 0700 -o caiwei-account -g caiwei-account /var/lib/caiwei-account
runuser -u caiwei-account -- python3 -B "$target/services/account_production.py" --check --site "$site" --workspace "$target" --database /var/lib/caiwei-account/accounts.sqlite
chmod 0600 /var/lib/caiwei-account/accounts.sqlite

backup=$(mktemp -d /var/backups/caiwei-app.XXXXXX)
cp -a "$config" "$backup/Caddyfile"
if [[ -e "$fragment" ]]; then cp -a "$fragment" "$backup/fragment"; fi
if [[ -e "$unit" ]]; then cp -a "$unit" "$backup/unit"; fi
previous=$(readlink "$base/current" || true)

rollback() {
    local status=$?
    trap - ERR
    if [[ -n "$previous" ]]; then
        ln -sfn "$previous" "$base/.rollback"
        mv -Tf "$base/.rollback" "$base/current"
    else
        systemctl disable --now caiwei-account.service || true
    fi
    cp -a "$backup/Caddyfile" "$config"
    if [[ -e "$backup/fragment" ]]; then cp -a "$backup/fragment" "$fragment"; fi
    if [[ -e "$backup/unit" ]]; then cp -a "$backup/unit" "$unit"; fi
    systemctl daemon-reload || true
    if [[ -n "$previous" ]]; then systemctl restart caiwei-account.service || true; fi
    systemctl reload caddy || true
    exit "$status"
}
trap rollback ERR

install -m 0644 "$target/services/tencent/caiwei-account.caddy" "$fragment"
python3 - "$config" "$backup/Caddyfile.next" <<'PY'
from pathlib import Path
import sys

src, out = (Path(name) for name in sys.argv[1:])
text = src.read_text()
anchor = 'caiweialevel.cn {\n'
include = '    import /etc/caddy/caiwei-account.caddy\n'
if text.splitlines().count('caiweialevel.cn {') != 1:
    raise SystemExit('Apex Caddy site block is not in the expected format')
if include not in text:
    text = text.replace('\n' + anchor, '\n' + anchor + include, 1) if not text.startswith(anchor) else anchor + include + text[len(anchor):]
out.write_text(text)
PY
caddy validate --config "$backup/Caddyfile.next" --adapter caddyfile

install -m 0644 "$target/services/tencent/caiwei-account.service" "$unit"
ln -sfn "$target" "$base/.next"
mv -Tf "$base/.next" "$base/current"
systemctl daemon-reload
systemctl restart caiwei-account.service
verify_health() {
    python3 -c 'import json,sys; h=json.load(sys.stdin); assert h["ready"] and h["paper2"] and h["grading"] and (sys.argv[1] == "0" or h["paper4"]) and (sys.argv[2] == "0" or (h["mathsPaper1"] and h["mathsPaper3"])) and (sys.argv[3] == "0" or h["physicsA2Paper4"]) and (sys.argv[4] == "0" or h["mathsPaper4"]); print(h)' "$paper4" "$maths" "$physics_a2_paper4" "$maths_paper4"
}
curl -fsS --retry 14 --retry-connrefused --retry-delay 1 -H 'Host: caiweialevel.cn' http://127.0.0.1:18991/api/account/health | verify_health

install -m 0644 "$backup/Caddyfile.next" "$config"
systemctl reload caddy
curl -fsS --max-time 12 --resolve caiweialevel.cn:443:127.0.0.1 https://caiweialevel.cn/api/account/health | verify_health
systemctl enable caiwei-account.service
trap - ERR
printf 'Deployed %s. Previous Caddy configuration saved under %s\n' "$release" "$backup"
