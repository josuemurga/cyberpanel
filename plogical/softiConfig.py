# -*- coding: utf-8 -*-
"""
SOFTI-MEJORA — valores propios de cada servidor para los módulos Softi.

Orden: variable de entorno > /etc/cyberpanel/softi.conf (CLAVE=valor) > valor por
defecto. El archivo vive fuera de /usr/local/CyberCP para sobrevivir al upgrade y
lo leen igual el panel, los hooks y el cron. No guardar secretos: es legible por todos.
"""
from __future__ import annotations

import os
from typing import Dict

CONF_PATH = "/etc/cyberpanel/softi.conf"


def _load(path: str = CONF_PATH) -> Dict[str, str]:
    values: Dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip("\"'")
    except OSError:
        pass
    return values


def get(key: str, default: str) -> str:
    return os.environ.get(key) or _load().get(key) or default
