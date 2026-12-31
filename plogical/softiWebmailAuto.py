#!/usr/local/CyberCP/bin/python
# -*- coding: utf-8 -*-
"""
SOFTI-MEJORA — webmail.<dominio> automático, como en cPanel.

Cada sitio principal tiene webmail.<dominio> → SoftiMail (SnappyMail) sin pasos
manuales:

  * Alta del sitio (createVirtualHost, que también usa el alta del ERP): lanza
    en segundo plano ``ensure``. Si la zona DNS es nuestra (delegada a
    ns1/ns2.softi.host) agrega ``webmail.<dom> A <IP>`` y crea el vhost
    webmail.<dom> (dueño admin, paquete SOFTI_WEBMAIL_PACKAGE, sin contar contra
    el paquete del cliente). El hook de softiWebmailProxy lo convierte en proxy.
  * Zona externa (Cloudflare, NS propios): solo deja aviso con el registro A que
    el cliente debe crear. ``backfill`` (cron diario) lo crea cuando ya resuelve.
  * Borrado del sitio (deleteVirtualHostConfigurations): borra webmail.<dom> si
    es de admin.

Uso:
  softiWebmailAuto.py status                 # qué dominio tiene, falta o espera DNS
  softiWebmailAuto.py backfill [--dry-run] [--all]
  softiWebmailAuto.py ensure <dominio> [--dry-run]
  softiWebmailAuto.py remove <dominio>
  softiWebmailAuto.py check                  # ¿sirve la configuración de este servidor?

Instalar cron y configuración: scripts/install-softi-webmail.sh
"""
from __future__ import annotations

import fcntl
import os
import subprocess
import sys
from contextlib import contextmanager
from random import randint
from typing import Dict, List, Optional

if __name__ == "__main__":
    sys.path.append("/usr/local/CyberCP")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "CyberCP.settings")
    import django

    django.setup()

from plogical import CyberCPLogFileWriter as logging
from plogical import softiConfig

PREFIX = "webmail."
NS_SUFFIX = softiConfig.get("SOFTI_NS_SUFFIX", "softi.host").strip(".").lower()
OWNER = softiConfig.get("SOFTI_WEBMAIL_OWNER", "admin")
PACKAGE = softiConfig.get("SOFTI_WEBMAIL_PACKAGE", "admin_SoftiEsencial")
PHP = softiConfig.get("SOFTI_WEBMAIL_PHP", "PHP 8.3")
LOCK_PATH = "/home/cyberpanel/softi-webmail-auto.lock"
PYTHON = "/usr/local/CyberCP/bin/python"
SELF = "/usr/local/CyberCP/plogical/softiWebmailAuto.py"
PUBLIC_RESOLVERS = ("1.1.1.1", "8.8.8.8")


def _log(msg: str) -> None:
    logging.CyberCPLogFileWriter.writeToFile(f"SOFTI webmailAuto: {msg}")


@contextmanager
def _lock():
    """Serializa altas/bajas: cada una reescribe httpd_config.conf y reinicia OLS."""
    os.makedirs(os.path.dirname(LOCK_PATH), exist_ok=True)
    with open(LOCK_PATH, "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


# ---------------------------------------------------------------- dominio


def _norm(domain: str) -> str:
    return (domain or "").strip().lower().rstrip(".")


def _subdomain_part(domain: str) -> str:
    import tldextract

    try:
        extract = tldextract.TLDExtract(cache_dir=None, suffix_list_urls=())
    except TypeError:
        extract = tldextract.TLDExtract(cache_dir=None, suffix_list_urls=None)
    return extract(domain).subdomain


def is_candidate_name(domain: str) -> bool:
    """Solo dominios raíz (ledmaker.com.pe sí; webmail.x, mail.x, demo.softi.host no)."""
    d = _norm(domain)
    if not d or "." not in d or d.startswith((PREFIX, "mail.", "www.")):
        return False
    try:
        return _subdomain_part(d) == ""
    except Exception as exc:
        _log(f"tldextract falló para {d}: {exc}")
        return False


def server_ip() -> str:
    try:
        with open("/etc/cyberpanel/machineIP") as handle:
            ip = handle.read().strip()
            if ip:
                return ip
    except OSError:
        pass
    from plogical.dnsUtilities import DNS

    return DNS.readMachineIP()


def _dig(*args: str) -> List[str]:
    try:
        out = subprocess.run(
            ["dig", "+short", "+time=3", "+tries=1", *args],
            capture_output=True, text=True, timeout=15,
        ).stdout
    except Exception:
        return []
    return [line.strip().rstrip(".").lower() for line in out.splitlines()
            if line.strip() and not line.startswith(";")]


def public_ns(domain: str) -> List[str]:
    for resolver in PUBLIC_RESOLVERS:
        ns = _dig("NS", domain, f"@{resolver}")
        if ns:
            return ns
    return []


def ns_is_ours(ns: List[str]) -> bool:
    return bool(ns) and all(n == NS_SUFFIX or n.endswith("." + NS_SUFFIX) for n in ns)


def resolves_here(domain: str, ns: List[str], ip: str) -> bool:
    """Pregunta a los NS autoritativos (no a un resolver público: evita cachear NXDOMAIN)."""
    for server in ns or PUBLIC_RESOLVERS:
        answers = _dig("A", PREFIX + domain, f"@{server}")
        if answers:
            return ip in answers
    return False


def webmail_site(domain: str):
    from websiteFunctions.models import Websites

    return Websites.objects.filter(domain=PREFIX + _norm(domain)).first()


def webmail_exists(domain: str) -> bool:
    from websiteFunctions.models import ChildDomains

    wm = PREFIX + _norm(domain)
    return webmail_site(domain) is not None or ChildDomains.objects.filter(domain=wm).exists()


def _local_zone(domain: str):
    from dns.models import Domains

    return Domains.objects.filter(name=_norm(domain)).first()


def has_mail(domain: str) -> bool:
    from mailServer.models import Domains as MailDomains

    return MailDomains.objects.filter(domain=_norm(domain)).exists()


# ---------------------------------------------------------------- SSL

ACME = "/root/.acme.sh/acme.sh"
ACME_WEBROOT = "/usr/local/lsws/Example/html"


def cert_issuer(host: str) -> str:
    path = f"/etc/letsencrypt/live/{host}/fullchain.pem"
    if not os.path.exists(path):
        return ""
    try:
        return subprocess.run(
            ["openssl", "x509", "-noout", "-issuer", "-in", path],
            capture_output=True, text=True, timeout=15,
        ).stdout.strip()
    except Exception:
        return ""


def cert_is_bad(host: str) -> bool:
    """Sin cert, de STAGING o autofirmado (CyberPanel emite primero contra staging y
    puede quedarse con ese si falla el paso de producción)."""
    issuer = cert_issuer(host)
    return (not issuer) or "STAGING" in issuer.upper() or "O = Dis" in issuer or "O=Dis" in issuer


def reissue_cert(host: str) -> Dict:
    live = f"/etc/letsencrypt/live/{host}"
    os.makedirs(live, exist_ok=True)
    issue = subprocess.run(
        [ACME, "--issue", "-d", host, "--webroot", ACME_WEBROOT,
         "--server", "letsencrypt", "--keylength", "ec-256", "--force"],
        capture_output=True, text=True, timeout=300,
    )
    if issue.returncode != 0:
        return {"ok": False, "message": (issue.stdout + issue.stderr)[-300:]}
    install = subprocess.run(
        [ACME, "--install-cert", "-d", host, "--ecc",
         "--cert-file", f"{live}/cert.pem", "--key-file", f"{live}/privkey.pem",
         "--fullchain-file", f"{live}/fullchain.pem"],
        capture_output=True, text=True, timeout=120,
    )
    if install.returncode != 0:
        return {"ok": False, "message": (install.stdout + install.stderr)[-300:]}
    try:
        from plogical import installUtilities

        installUtilities.installUtilities.reStartLiteSpeed()
    except Exception as exc:
        _log(f"restart tras reemitir {host}: {exc}")
    ok = not cert_is_bad(host)
    _log(f"{host}: certificado reemitido en producción: {ok} ({cert_issuer(host)})")
    return {"ok": ok, "message": cert_issuer(host)}


# ---------------------------------------------------------------- plan


def plan(domain: str) -> Dict:
    """Qué toca hacer con webmail.<dominio>, sin cambiar nada."""
    d = _norm(domain)
    ip = server_ip()
    record = {"type": "A", "name": PREFIX + d, "value": ip}
    base = {"domain": d, "webmail": PREFIX + d, "record": record}
    if not is_candidate_name(d):
        return {**base, "status": "skipped", "message": "No es un dominio raíz"}
    if webmail_exists(d):
        if webmail_site(d) is not None and cert_is_bad(PREFIX + d):
            return {**base, "status": "bad_ssl",
                    "message": f"{PREFIX + d} existe pero su certificado es staging/autofirmado/ausente: "
                               f"{cert_issuer(PREFIX + d) or 'sin certificado'}"}
        return {**base, "status": "exists", "message": f"{PREFIX + d} ya existe"}

    ns = public_ns(d)
    ours = ns_is_ours(ns)
    zone = _local_zone(d)
    if ours and zone is not None:
        return {**base, "status": "create", "dns": "softi", "ns": ns,
                "message": f"DNS en {NS_SUFFIX}: se agrega el A y se crea {PREFIX + d}"}
    if resolves_here(d, ns, ip):
        return {**base, "status": "create", "dns": "external", "ns": ns,
                "message": f"{PREFIX + d} ya apunta aquí: se crea el sitio"}
    return {**base, "status": "external_dns", "dns": "external", "ns": ns,
            "message": (f"La zona DNS de {d} no está en {NS_SUFFIX} ({', '.join(ns) or 'sin NS'}). "
                        f"El cliente debe crear el registro A {PREFIX + d} → {ip}; "
                        "el webmail se crea solo en la siguiente pasada diaria.")}


# ---------------------------------------------------------------- acciones


def _add_dns_record(domain: str, ip: str) -> str:
    from dns.models import Records
    from plogical.dnsUtilities import DNS

    zone = _local_zone(domain)
    if zone is None:
        return "sin zona local"
    name = PREFIX + _norm(domain)
    current = Records.objects.filter(name=name, type__in=["A", "CNAME"])
    if current.filter(type="A", content=ip).exists():
        return "A ya existía"
    if current.exists():
        return "ya hay otro A/CNAME: no se toca"
    DNS.createDNSRecord(zone, name, "A", ip, 0, 3600)
    return "A agregado"


def _external_app(name: str) -> str:
    import re

    from websiteFunctions.models import Websites

    app = "".join(re.findall("[a-zA-Z]+", name))[:5] + str(randint(1000, 9999))
    counter = 0
    while Websites.objects.filter(externalApp=app).exists():
        app = f"{app}{counter}"
        counter += 1
    return app


def _create_site(domain: str) -> Dict:
    from plogical.virtualHostUtilities import virtualHostUtilities

    name = PREFIX + _norm(domain)
    status_path = f"/home/cyberpanel/softi-webmail-{randint(10000, 99999)}"
    ok, msg = virtualHostUtilities.createVirtualHost(
        name, f"webmaster@{_norm(domain)}", PHP, _external_app(name), 1,
        0, 0, OWNER, PACKAGE, 0, status_path, None, 1,
    )
    try:
        os.remove(status_path)
    except OSError:
        pass
    return {"ok": bool(ok), "message": msg}


def ensure(domain: str, dry_run: bool = False) -> Dict:
    d = _norm(domain)
    with _lock():
        result = plan(d)
        if result["status"] == "bad_ssl" and not dry_run:
            fixed = reissue_cert(PREFIX + d)
            result["status"] = "ssl_fixed" if fixed["ok"] else "failed"
            result["message"] = fixed["message"]
            return result
        if result["status"] != "create" or dry_run:
            if result["status"] == "external_dns" and not dry_run:
                _log(f"AVISO {result['message']}")
            return result
        if result.get("dns") == "softi":
            result["dnsRecord"] = _add_dns_record(d, result["record"]["value"])
        created = _create_site(d)
        result["status"] = "created" if created["ok"] else "failed"
        result["message"] = created["message"] if not created["ok"] else f"{PREFIX + d} creado"
        if created["ok"] and cert_is_bad(PREFIX + d):
            fixed = reissue_cert(PREFIX + d)
            result["message"] += f"; SSL reemitido en producción: {fixed['ok']}"
            if not fixed["ok"]:
                result["status"] = "created_bad_ssl"
        _log(f"{d}: {result['status']} — {result['message']}")
        return result


def remove(domain: str) -> Dict:
    d = _norm(domain)
    name = PREFIX + d
    site = webmail_site(d)
    if site is None:
        return {"domain": d, "status": "absent"}
    owner = getattr(getattr(site, "admin", None), "userName", None)
    if owner != OWNER:
        return {"domain": d, "status": "kept", "message": f"{name} es de {owner}, no de {OWNER}"}
    from plogical.vhost import vhost

    with _lock():
        ok = vhost.deleteVirtualHostConfigurations(name)
        try:
            from dns.models import Records

            Records.objects.filter(name=name, type="A").delete()
        except Exception:
            pass
    _log(f"{name} borrado junto con {d}: {ok}")
    return {"domain": d, "status": "deleted" if ok else "failed"}


# ---------------------------------------------------------------- hooks


def on_site_created(domain: str) -> None:
    """Hook de createVirtualHost: no bloquea el alta del sitio principal."""
    d = _norm(domain)
    if not is_candidate_name(d) or not os.path.exists(SELF):
        return
    subprocess.Popen(
        [PYTHON, SELF, "ensure", d],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True, close_fds=True,
    )
    _log(f"{d}: alta de {PREFIX + d} lanzada en segundo plano")


def on_site_deleted(domain: str) -> None:
    """Hook de deleteVirtualHostConfigurations (ya corre fuera del request)."""
    d = _norm(domain)
    if d.startswith(PREFIX) or not is_candidate_name(d):
        return
    remove(d)


# ---------------------------------------------------------------- lotes


def candidates(require_mail: bool = True) -> List[str]:
    from websiteFunctions.models import Websites

    out = []
    for site in Websites.objects.order_by("domain"):
        d = _norm(site.domain)
        if is_candidate_name(d) and (not require_mail or has_mail(d)):
            out.append(d)
    return out


def backfill(dry_run: bool = False, require_mail: bool = True) -> List[Dict]:
    results = []
    for d in candidates(require_mail):
        if webmail_exists(d) and not (webmail_site(d) is not None and cert_is_bad(PREFIX + d)):
            continue
        try:
            results.append(ensure(d, dry_run=dry_run))
        except Exception as exc:
            results.append({"domain": d, "status": "failed", "message": str(exc)})
    return results


def check_config() -> List[str]:
    """Problemas de configuración que harían fallar todas las altas."""
    from loginSystem.models import Administrator
    from packages.models import Package

    problems = []
    if not Administrator.objects.filter(userName=OWNER).exists():
        problems.append(f"SOFTI_WEBMAIL_OWNER: no existe el usuario {OWNER}")
    if not Package.objects.filter(packageName=PACKAGE).exists():
        problems.append(f"SOFTI_WEBMAIL_PACKAGE: no existe el paquete {PACKAGE}")
    php_dir = "/usr/local/lsws/lsphp" + "".join(c for c in PHP if c.isdigit())
    if not os.path.isdir(php_dir):
        problems.append(f"SOFTI_WEBMAIL_PHP: {PHP} no está instalado ({php_dir})")
    return problems


def _print(rows: List[Dict]) -> None:
    for r in rows:
        print(f"{r.get('status', '?'):13} {r.get('domain', ''):40} {r.get('message', '')}")


def main(argv: Optional[List[str]] = None) -> int:
    import argparse

    p = argparse.ArgumentParser(description="webmail.<dominio> automático (Softi)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("check")
    b = sub.add_parser("backfill")
    b.add_argument("--dry-run", action="store_true")
    b.add_argument("--all", action="store_true", help="incluye sitios sin dominio de correo")
    e = sub.add_parser("ensure")
    e.add_argument("domain")
    e.add_argument("--dry-run", action="store_true")
    r = sub.add_parser("remove")
    r.add_argument("domain")
    args = p.parse_args(argv)

    if args.cmd == "check":
        problems = check_config()
        print("\n".join(f"✗ {p}" for p in problems)
              or f"✓ NS {NS_SUFFIX} · dueño {OWNER} · paquete {PACKAGE} · {PHP}")
        return 1 if problems else 0
    if args.cmd == "status":
        _print([plan(d) for d in candidates(require_mail=True)])
    elif args.cmd == "backfill":
        rows = backfill(dry_run=args.dry_run, require_mail=not args.all)
        _print(rows or [{"status": "ok", "message": "Todos los dominios con correo tienen webmail"}])
    elif args.cmd == "ensure":
        _print([ensure(args.domain, dry_run=args.dry_run)])
    elif args.cmd == "remove":
        _print([remove(args.domain)])
    return 0


if __name__ == "__main__":
    sys.exit(main())
