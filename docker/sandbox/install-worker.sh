#!/bin/sh
# Run as root from a trusted checkout. The argument is the existing Web service group.
set -eu
group=${1:?usage: install-worker.sh WEB_GROUP}
getent group "$group" >/dev/null
if ! getent -s files passwd mosaic-executor >/dev/null; then
    if systemctl is-active --quiet "mosaic-sandbox@$group.service"; then
        systemctl stop "mosaic-sandbox@$group.service"
    fi
    useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin mosaic-executor
fi
cd "$(dirname "$0")/../.."
install -d -m 0755 /opt/mosaic-sandbox/sandbox
for module in worker executor wire; do
    install -m 0644 "backend/app/engine/assistant/sandbox/$module.py" /opt/mosaic-sandbox/sandbox/
done
install -m 0644 docker/sandbox/mosaic-sandbox@.service /etc/systemd/system/
systemctl daemon-reload
systemctl restart "mosaic-sandbox@$group.service"
systemctl enable "mosaic-sandbox@$group.service"
