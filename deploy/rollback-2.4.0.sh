#!/usr/bin/env bash
# naked-k v2.4.0 一键回滚（需 root）。把升级前的备份目录恢复回去。
set -euo pipefail
BK="${1:-}"
[ -n "$BK" ] || { echo "usage: $0 /root/backups/nakedk-pre-2.4.0-YYYYMMDD-HHMMSS"; exit 2; }
[ -d "$BK" ] || { echo "backup dir not found: $BK"; exit 2; }
echo "=== 将回滚到: $BK ==="
echo "此操作会停止 nakedk-dashboard 并用备份覆盖 /opt/apps/nakedk-dashboard"
read -r -p "确认回滚? [yes/N] " ans
[ "$ans" = "yes" ] || { echo "cancelled"; exit 1; }

systemctl stop nakedk-dashboard || true
if [ -f "$BK/instance.tar.gz" ]; then
  rm -rf /opt/apps/nakedk-dashboard
  tar xzf "$BK/instance.tar.gz" -C /opt/apps
  echo "instance restored"
else
  echo "NO instance.tar.gz in backup" >&2; exit 3
fi
for u in nakedk-dashboard.service; do
  [ -f "$BK/$u" ] && cp -a "$BK/$u" /etc/systemd/system/ && echo "restored $u"
done
systemctl daemon-reload
systemctl start nakedk-dashboard
sleep 2
systemctl is-active nakedk-dashboard
echo "ROLLBACK_DONE"
