"""Cambio de paquete de un sitio (alta con el plan correcto y upgrades desde el ERP)."""

import json
import os


def set_package(domain: str, package_name: str) -> dict:
    from loginSystem.models import Administrator
    from packages.models import Package
    from websiteFunctions.models import Websites
    from websiteFunctions.website import WebsiteManager

    site = Websites.objects.filter(domain=domain).first()
    if not site:
        return {'status': 0, 'error_message': 'Sitio no encontrado', 'notFound': True}
    pkg = Package.objects.filter(packageName=(package_name or '').strip()).first()
    if not pkg:
        return {'status': 0, 'error_message': f'No existe el paquete {package_name}'}
    if site.package_id == pkg.pk:
        return {'status': 1, 'domain': domain, 'package': pkg.packageName, 'changed': False}

    admin = Administrator.objects.filter(
        userName=os.environ.get('SOFTI_CP_ADMIN_USER', 'admin')
    ).first()
    # Mismo dueño, correo y PHP: solo cambia el paquete (y su cuota de disco).
    response = WebsiteManager().saveWebsiteChanges(admin.pk, {
        'domain': domain,
        'packForWeb': pkg.packageName,
        'email': site.adminEmail,
        'phpVersion': site.phpSelection,
        'admin': site.admin.userName,
    })
    data = json.loads(response.content.decode())
    ok = data.get('saveStatus') == 1 or data.get('status') == 1
    site.refresh_from_db()
    ok = ok and site.package_id == pkg.pk
    return {'status': 1 if ok else 0, 'domain': domain, 'package': pkg.packageName,
            'changed': ok, 'error_message': None if ok else data.get('error_message')}
