"""
Vista previa de un sitio en un subdominio (ej. cliente-xxxx.softi.host).

Usa el «subdominio alias» de CyberPanel: vhost y SSL propios, pero el mismo
public_html del sitio principal. Sirve mientras el DNS del dominio real aún no
apunta al hosting (el SSL del alias no depende de ese DNS).
"""

import json
import os
import re

from .provision import _wait_status

HOST_RE = re.compile(r'^(?!-)[a-z0-9-]{1,63}(?<!-)(\.(?!-)[a-z0-9-]{1,63}(?<!-))+$')

# Registro de vistas previas aprobadas por la API (host -> sitio principal).
# virtualHostUtilities.createDomain lo consulta (SOFTI-MEJORA) para que una
# vista previa no consuma el cupo de dominios del paquete del cliente.
REGISTRY_PATH = os.environ.get('SOFTI_PREVIEWS_PATH', '/etc/cyberpanel/softi-previews.json')


def _read_registry() -> dict:
    try:
        with open(REGISTRY_PATH, encoding='utf-8') as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_registry(data: dict) -> None:
    # En el mismo archivo y con bloqueo: el proceso del panel puede escribir
    # este archivo (660 root:cyberpanel) pero no crear otros en /etc/cyberpanel.
    import fcntl

    with open(REGISTRY_PATH, 'r+', encoding='utf-8') as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.seek(0)
        fh.truncate()
        json.dump(data, fh, indent=2, sort_keys=True)


def _register(master: str, host: str) -> None:
    data = _read_registry()
    data[host] = master
    _write_registry(data)


def _unregister(host: str) -> None:
    data = _read_registry()
    if data.pop(host, None) is not None:
        _write_registry(data)


def es_preview_aprobada(master: str, host: str) -> bool:
    return _read_registry().get((host or '').strip().lower()) == (master or '').strip().lower()


def previews_de(master: str) -> set:
    master = (master or '').strip().lower()
    return {h for h, m in _read_registry().items() if m == master}


def _admin():
    from loginSystem.models import Administrator

    return Administrator.objects.filter(
        userName=os.environ.get('SOFTI_CP_ADMIN_USER', 'admin')
    ).first()


def _es_preview_de(child, site) -> bool:
    """Solo alias de ESTE sitio que sirven su public_html (nunca su propia carpeta)."""
    return (
        child.master_id == site.pk
        and int(getattr(child, 'alais', 0) or 0) == 1
        and (child.path or '').rstrip('/') == f'/home/{site.domain}/public_html'
    )


def list_previews(domain: str) -> list:
    from websiteFunctions.models import ChildDomains, Websites

    site = Websites.objects.filter(domain=domain).first()
    if not site:
        return []
    return [
        {'domain': c.domain, 'ssl': bool(c.ssl)}
        for c in ChildDomains.objects.filter(master=site)
        if _es_preview_de(c, site)
    ]


def create_preview(domain: str, preview_host: str) -> dict:
    from websiteFunctions.models import ChildDomains, Websites
    from websiteFunctions.website import WebsiteManager

    preview_host = (preview_host or '').strip().lower()
    if not HOST_RE.match(preview_host) or preview_host == domain:
        return {'status': 0, 'error_message': 'previewDomain inválido'}

    site = Websites.objects.filter(domain=domain).first()
    if not site:
        return {'status': 0, 'error_message': 'Sitio no encontrado', 'notFound': True}

    existing = ChildDomains.objects.filter(domain=preview_host).first()
    if existing:
        if _es_preview_de(existing, site):
            return {'status': 1, 'domain': domain, 'previewDomain': preview_host,
                    'alreadyExisted': True}
        return {'status': 0, 'error_message': 'Ese subdominio ya existe para otro sitio',
                'conflict': True}
    if Websites.objects.filter(domain=preview_host).exists():
        return {'status': 0, 'error_message': 'Ese nombre ya es un sitio del panel',
                'conflict': True}

    admin = _admin()
    if admin is None:
        return {'status': 0, 'error_message': 'No existe el administrador del panel'}

    _register(domain, preview_host)
    response = WebsiteManager().submitDomainCreation(admin.pk, {
        'masterDomain': domain,
        'domainName': preview_host,
        'alias': 1,          # mismo public_html del sitio principal
        'ssl': 1,
        'path': '',
        'openBasedir': 0,
        'phpSelection': site.phpSelection,
    })
    data = json.loads(response.content.decode())
    if data.get('createWebSiteStatus') != 1:
        _unregister(preview_host)
        return {'status': 0, 'error_message': data.get('error_message') or 'No se pudo crear'}

    log = _wait_status(data.get('tempStatusPath'), timeout=180)
    if '[200]' not in log:
        if not ChildDomains.objects.filter(domain=preview_host).exists():
            _unregister(preview_host)
        last = log.strip().splitlines()[-1] if log.strip() else 'El alta no terminó'
        return {'status': 0, 'error_message': last[:400]}

    child = ChildDomains.objects.filter(domain=preview_host).first()
    return {'status': 1, 'domain': domain, 'previewDomain': preview_host,
            'ssl': bool(child and child.ssl), 'alreadyExisted': False}


def delete_preview(domain: str, preview_host: str) -> dict:
    from websiteFunctions.models import ChildDomains, Websites
    from websiteFunctions.website import WebsiteManager

    preview_host = (preview_host or '').strip().lower()
    site = Websites.objects.filter(domain=domain).first()
    child = ChildDomains.objects.filter(domain=preview_host).first()
    if not site or not child:
        return {'status': 1, 'message': 'La vista previa no existía', 'notFound': True}
    if not _es_preview_de(child, site):
        return {'status': 0, 'error_message': 'No es una vista previa de este sitio'}

    admin = _admin()
    # DeleteDocRoot=0 SIEMPRE: la carpeta es el public_html del sitio real.
    response = WebsiteManager().submitDomainDeletion(admin.pk, {
        'websiteName': preview_host,
        'DeleteDocRoot': 0,
    })
    data = json.loads(response.content.decode())
    ok = data.get('websiteDeleteStatus') == 1 or data.get('status') == 1
    if ok:
        _unregister(preview_host)
    return {'status': 1 if ok else 0, 'domain': domain, 'previewDomain': preview_host,
            'error_message': None if ok else data.get('error_message')}
