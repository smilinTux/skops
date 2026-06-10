"""itsm/netbox.py — NetBox adapter (L1-2 CMDB: DCIM / IPAM).

NetBox is a CMDB-only source (no ITSM tickets), so it implements the cmdb-port
exclusively. The DCIM `/api/dcim/devices/` endpoint returns a paginated
`{"count":N,"results":[...]}` envelope; each device carries name, device_type,
device_role, site, status, primary_ip. We normalize devices into "Host"
ConfigItems for the internal AGE graph.

Standalone-testable: parse_cis() takes the decoded list/envelope (a fixture).
Live fetch goes through the injected transport against /api/dcim/devices/.
"""

from __future__ import annotations

import logging
from typing import Any

from .port import CMDBAdapter, ConfigItem

logger = logging.getLogger("skops.itsm.netbox")


class NetBoxAdapter(CMDBAdapter):
    source = "netbox"

    def parse_cis(self, payload: Any) -> list[ConfigItem]:
        results = self._extract_results(payload)
        if results is None:
            logger.debug("netbox payload not parseable: %s", type(payload).__name__)
            return []

        cis: list[ConfigItem] = []
        for d in results:
            if not isinstance(d, dict):
                continue
            name = str(d.get("name") or "").strip()
            if not name:
                continue

            status = self._nested(d.get("status"), "value", default="unknown")
            role = self._nested(d.get("device_role") or d.get("role"), "name", default="")
            model = self._nested(d.get("device_type"), "model", default="")
            site = self._nested(d.get("site"), "name", default="")
            ip = self._ip(d.get("primary_ip") or d.get("primary_ip4"))

            cis.append(ConfigItem(
                source=self.source,
                name=name,
                ci_type="Host",
                status=str(status).lower(),
                ip=ip,
                role=str(role),
                attrs={
                    "model": str(model),
                    "site": str(site),
                    "serial": str(d.get("serial") or ""),
                },
                raw=d,
            ))
        return cis

    @staticmethod
    def _extract_results(payload: Any) -> list | None:
        if isinstance(payload, list):
            return payload
        if isinstance(payload, dict):
            v = payload.get("results")
            if isinstance(v, list):
                return v
        return None

    @staticmethod
    def _nested(obj: Any, key: str, default: str = "") -> str:
        if isinstance(obj, dict):
            return str(obj.get(key, default) or default)
        if obj is None:
            return default
        return str(obj)

    @staticmethod
    def _ip(primary_ip: Any) -> str:
        if isinstance(primary_ip, dict):
            addr = str(primary_ip.get("address") or "")
            return addr.split("/")[0] if addr else ""
        return ""

    def fetch(self) -> list[ConfigItem]:
        if self.transport is None:
            raise RuntimeError("netbox: no transport injected (live fetch unavailable)")
        url = f"{self.base_url}/api/dcim/devices/?limit=500"
        payload = self.transport.get(url, token=self.token)
        return self.parse_cis(payload)
