#!/usr/bin/env bash
# install-softi-webmail.sh — SOFTI-MEJORA
#
# Instala en este servidor lo que webmail.<dominio> automático necesita fuera del
# repo. Se puede correr las veces que haga falta; softi-upgrade.sh lo corre al final.
#
#   bash scripts/install-softi-webmail.sh              # instala o actualiza
#   bash scripts/install-softi-webmail.sh --check      # solo verifica, no cambia nada
#   bash scripts/install-softi-webmail.sh --uninstall  # quita cron y logrotate
#
# Instala:
#   /etc/cyberpanel/softi.conf      valores de este servidor (si existe, no se toca)
#   /etc/cron.d/softi-webmail       backfill diario
#   /etc/logrotate.d/softi-webmail  rotación del log
#
# Usa /etc/cron.d y no `crontab -e` porque upgrade.py reescribe el crontab de root.

set -euo pipefail

CYBERCP=/usr/local/CyberCP
CONF=/etc/cyberpanel/softi.conf
CRON=/etc/cron.d/softi-webmail
ROTATE=/etc/logrotate.d/softi-webmail
LOG=/var/log/softi-webmail.log
MODO="${1:-install}"

falla() { echo "ERROR: $*" >&2; exit 1; }
[[ $EUID -eq 0 ]] || falla "ejecutar como root"

quitar_crontab_antiguo() {
  # Antes de este script la tarea iba en el crontab de root: evitar que corra dos veces.
  local actual
  actual=$(crontab -l 2>/dev/null || true)
  if grep -q "softiWebmailAuto.py backfill" <<<"$actual"; then
    mkdir -p /root/softi-backups
    printf '%s\n' "$actual" > "/root/softi-backups/crontab-$(date +%Y%m%d%H%M%S).txt"
    { grep -v "softiWebmailAuto.py backfill" <<<"$actual" || true; } | crontab -
    echo "crontab de root: quitada la línea antigua (respaldo en /root/softi-backups)"
  fi
}

verificar() {
  local mal=0 c
  for c in dig openssl flock; do
    command -v "$c" >/dev/null || { echo "✗ falta el comando $c"; mal=1; }
  done
  [[ -x /root/.acme.sh/acme.sh ]] || { echo "✗ falta /root/.acme.sh/acme.sh"; mal=1; }
  [[ -s /etc/cyberpanel/machineIP ]] || { echo "✗ falta /etc/cyberpanel/machineIP"; mal=1; }
  (cd "$CYBERCP" && bin/python plogical/softiWebmailAuto.py check) || mal=1
  return $mal
}

case "$MODO" in
  --check)
    ok=0
    verificar || ok=1
    for f in "$CONF" "$CRON" "$ROTATE"; do
      if [[ -f "$f" ]]; then echo "✓ $f"; else echo "✗ falta $f"; ok=1; fi
    done
    exit $ok
    ;;
  --uninstall)
    rm -f "$CRON" "$ROTATE"
    echo "Quitados $CRON y $ROTATE. Se conservan $CONF, $LOG y los webmail.* creados."
    ;;
  install)
    if [[ ! -f "$CONF" ]]; then
      cat > "$CONF" <<'CONF_EOF'
# Valores Softi de este servidor (los lee plogical/softiConfig.py). Sin secretos.
# Descomentar solo lo que cambie respecto al valor mostrado.

# Dominio de los nameservers propios (ns1.<valor>, ns2.<valor>)
#SOFTI_NS_SUFFIX=softi.host

# SnappyMail al que apuntan los webmail.* (siempre HTTPS)
#SOFTI_SNAPPYMAIL_BACKEND=https://panel.softi.host:8090

# Dueño, paquete y PHP de los sitios webmail.*
#SOFTI_WEBMAIL_OWNER=admin
#SOFTI_WEBMAIL_PACKAGE=admin_SoftiEsencial
#SOFTI_WEBMAIL_PHP=PHP 8.3
CONF_EOF
      chmod 644 "$CONF"
      echo "Creado $CONF: revisar los valores de este servidor"
    fi
    verificar || falla "corregir lo anterior (valores en $CONF) y volver a correr; el cron no se instaló"

    cat > "$CRON" <<CRON_EOF
# Generado por $CYBERCP/scripts/install-softi-webmail.sh — no editar a mano.
SHELL=/bin/sh
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
30 4 * * * root cd $CYBERCP && bin/python plogical/softiWebmailAuto.py backfill >> $LOG 2>&1
CRON_EOF
    chmod 644 "$CRON"

    cat > "$ROTATE" <<ROTATE_EOF
$LOG {
    su root root
    monthly
    rotate 6
    compress
    missingok
    notifempty
}
ROTATE_EOF
    chmod 644 "$ROTATE"
    quitar_crontab_antiguo
    echo "Instalado: $CRON · $ROTATE · log en $LOG"
    ;;
  *) falla "opción desconocida: $MODO (usar --check o --uninstall)" ;;
esac
