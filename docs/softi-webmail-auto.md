# webmail.<dominio> automático (como cPanel)

Todo sitio principal tiene `webmail.<dominio>` → SoftiMail (SnappyMail en
`panel.softi.host:8090/snappymail`) sin pasos manuales.

Código: `plogical/softiWebmailAuto.py` (+ `plogical/softiWebmailProxy.py`, que
convierte el vhost en proxy).

## Cuándo pasa

| Evento | Qué hace |
|---|---|
| Alta de sitio (`createVirtualHost`: panel, CLI `cyberpanel createWebsite` y alta del ERP) | Al terminar (`[200]`) lanza en segundo plano `softiWebmailAuto.py ensure <dom>`. No alarga el alta. |
| `ensure`, zona en `ns1/ns2.softi.host` | Agrega `webmail.<dom> A <IP>` en PowerDNS y crea el vhost `webmail.<dom>` (dueño `admin`, paquete `admin_SoftiEsencial`, SSL Let's Encrypt). El hook de `softiWebmailProxy` lo deja como proxy. |
| `ensure`, zona externa (Cloudflare, NS propios) | Si `webmail.<dom>` ya apunta aquí (consulta a los NS autoritativos), crea el vhost. Si no, deja **aviso** en el log de CyberPanel con el registro A que debe crear el cliente. |
| Alta por ERP (`erpIntegration` provision) | La respuesta trae `webmail: {status, record, message}`; `status` es `creating`, `exists`, `external_dns` o `skipped`. Con `external_dns` el ERP muestra al cliente el registro A. |
| Borrado de sitio (`vhost.deleteVirtualHostConfigurations`) | Borra `webmail.<dom>` si su dueño es `admin` (no toca uno creado por un cliente). |

**SSL**: el `sslUtilities` de CyberPanel original emite primero contra el staging de
Let's Encrypt y luego contra producción; si el segundo paso falla, el sitio puede
quedar con un certificado `(STAGING)` aunque el alta diga success (pasó el
20/12/2026 con 2 de 12). `ensure` y `backfill` revisan el emisor de
`webmail.<dom>` y, si es staging, autofirmado o no existe, lo reemiten con
`acme.sh --server letsencrypt --keylength ec-256` y `--install-cert` en
`/etc/letsencrypt/live/<host>/`. `status` lo muestra como `bad_ssl`.

Solo dominios raíz: `webmail.*`, `mail.*`, `www.*` y subdominios (vistas previas
`*.softi.host`) se ignoran, así el hook no se llama a sí mismo.

Altas y bajas se serializan con `flock` en `/home/cyberpanel/softi-webmail-auto.lock`
(cada una reescribe `httpd_config.conf` y reinicia OLS).

## Mantenimiento

```bash
cd /usr/local/CyberCP
bin/python plogical/softiWebmailAuto.py status              # tiene / falta / espera DNS
bin/python plogical/softiWebmailAuto.py backfill --dry-run
bin/python plogical/softiWebmailAuto.py backfill            # crea los que falten
bin/python plogical/softiWebmailAuto.py ensure ejemplo.com
bin/python plogical/softiWebmailAuto.py remove ejemplo.com
```

`backfill` solo mira dominios con correo (`e_domains`); `--all` incluye el resto.
Cron diario sugerido, para recoger las zonas externas cuando el cliente ya creó el A:

```cron
30 4 * * * cd /usr/local/CyberCP && bin/python plogical/softiWebmailAuto.py backfill >> /home/cyberpanel/softi-webmail-auto.log 2>&1
```

Variables opcionales: `SOFTI_WEBMAIL_PACKAGE`, `SOFTI_WEBMAIL_OWNER`,
`SOFTI_WEBMAIL_PHP`, `SOFTI_NS_SUFFIX`.

## Por qué un vhost por dominio y no uno único

Evaluado (20/12/2026):

- **Vhost único con todos los `webmail.*`**: OpenLiteSpeed sirve un solo
  certificado por vhost. Habría que emitir un certificado con todos los nombres
  (SAN): si un dominio deja de apuntar aquí, falla la renovación de todos. Además
  `renew.py`, el borrado y el listado del panel trabajan sobre filas `Websites`;
  un vhost fuera del modelo no se renueva ni se borra solo.
- **Un vhost por dominio** (lo que hay): SSL por SNI con su propio certificado,
  renovación y borrado normales de CyberPanel.
- **Costo real**: no era el usuario Linux (inactivo) sino el `lsphp` que OLS
  arranca con `autoStart 1` en cada vhost: ~43 MB por `webmail.*` sin atender
  nunca una petición PHP. `softiWebmailProxy.configure` ahora quita el
  `scripthandler` y el `extprocessor` lsapi de los `webmail.*`; con el reinicio de
  OLS esos procesos desaparecen.

Si se cambia la versión de PHP de un `webmail.*` desde el panel, CyberPanel
vuelve a escribir el bloque lsapi; correr
`bin/python -c "from plogical.softiWebmailProxy import configure_all; configure_all()"`
lo limpia otra vez.
