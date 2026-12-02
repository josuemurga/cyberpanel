"""
SOFTI-MEJORA: host canónico del panel.

Las URL antiguas (cyberpanel.softi.host, con o sin :8090) redirigen 301 a
https://panel.softi.host conservando ruta y query. /api/ queda fuera para no
romper integraciones (el ERP) que aún usen el host antiguo: un 301 en un POST
haría fallar la llamada.

Config por variables de entorno (opcional):
  SOFTI_PANEL_HOST          host canónico           (panel.softi.host)
  SOFTI_PANEL_LEGACY_HOSTS  hosts antiguos, CSV      (cyberpanel.softi.host)
"""

import os

from django.http import HttpResponsePermanentRedirect

CANONICAL = os.environ.get('SOFTI_PANEL_HOST', 'panel.softi.host').strip().lower()
LEGACY = {
    h.strip().lower()
    for h in os.environ.get('SOFTI_PANEL_LEGACY_HOSTS', 'cyberpanel.softi.host').split(',')
    if h.strip()
}


def _host_sin_puerto(request) -> str:
    # HTTP_HOST directo: get_host() lanza DisallowedHost antes de poder redirigir.
    host = (request.META.get('HTTP_HOST') or '').strip().lower()
    if host.startswith('['):  # IPv6 literal
        return host.split(']')[0] + ']'
    return host.split(':')[0]


class SoftiCanonicalHostMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (
            CANONICAL
            and _host_sin_puerto(request) in LEGACY
            and not request.path.startswith('/api/')
        ):
            return HttpResponsePermanentRedirect(
                'https://' + CANONICAL + request.get_full_path()
            )
        return self.get_response(request)


# Rutas que dependen del proveedor (servicios de pago de CyberPanel, respaldos
# remotos, límites de correo) o son publicidad. Los clientes no las usan.
RUTAS_SOLO_ADMIN = (
    '/base/buildServices',
    '/backup/OneClickBackups',
    '/IncrementalBackups/',
    '/email/EmailLimits',
    '/emailPremium/',
    '/aiscanner/',
    '/emailDelivery/',
)


def _es_cliente(request) -> bool:
    """Usuario con sesión y ACL sin permisos de admin (rol «user»/reseller)."""
    try:
        user_id = request.session.get('userID')
    except Exception:
        return False
    if not user_id:
        return False
    from loginSystem.models import Administrator

    admin = Administrator.objects.filter(pk=user_id).select_related('acl').first()
    acl = getattr(admin, 'acl', None)
    return admin is not None and int(getattr(acl, 'adminStatus', 0) or 0) != 1


class SoftiClienteRestriccionesMiddleware:
    """
    SOFTI-MEJORA: un cliente que entra por URL directa a una función Premium
    vuelve al dashboard (o recibe 403 JSON si es una llamada AJAX).
    Va después de SessionMiddleware.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path
        if path.startswith(RUTAS_SOLO_ADMIN) and _es_cliente(request):
            if request.method == 'GET':
                from django.shortcuts import redirect

                return redirect('/base/')
            from django.http import JsonResponse

            return JsonResponse(
                {'status': 0, 'error_message': 'Función no disponible en tu plan.'},
                status=403,
            )
        return self.get_response(request)
