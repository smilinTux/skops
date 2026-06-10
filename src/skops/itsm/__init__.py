"""skops.itsm — external ITSM/CMDB ingest+sync adapters (ports/adapters, L1-L3).

Two ports plus their concrete adapters, mirroring skops.monitoring exactly:

  ITSM port (ITSMAdapter + ITSMTicket + TicketKind/TicketState):
      ITopAdapter         — iTop (L2, self-hosted ITIL, REST core/get)
      FreshserviceAdapter — Freshservice (L3, SaaS, REST API v2)
      ServiceNowAdapter   — ServiceNow (L3, enterprise, Table API)

  CMDB port (CMDBAdapter + ConfigItem):
      NetBoxAdapter       — NetBox (L1-2, DCIM/IPAM devices)
      ITopCMDBAdapter     — iTop FunctionalCI/Server (L2-3)

Open external INCIDENTS flow into ITIL incident creation via skops.itsm.ingest
(reusing itil_flow). External CONFIG ITEMS flow into the internal AGE-graph CMDB
via the same ingest module (reusing cmdb_sync._merge_node) — no graph logic is
duplicated, only normalized + handed off.

Adapters take an INJECTED transport (port.Transport / FakeTransport in tests,
RequestsTransport live) so they are standalone-testable against fixtures with no
live iTop / Freshservice / ServiceNow / NetBox server.
"""

from __future__ import annotations

from typing import Optional

from .port import (
    CMDBAdapter,
    ConfigItem,
    FakeTransport,
    ITSMAdapter,
    ITSMTicket,
    RequestsTransport,
    TicketKind,
    TicketState,
    Transport,
)
from .itop import ITopAdapter, ITopCMDBAdapter
from .freshservice import FreshserviceAdapter
from .servicenow import ServiceNowAdapter
from .netbox import NetBoxAdapter

__all__ = [
    # ports
    "ITSMAdapter",
    "ITSMTicket",
    "TicketKind",
    "TicketState",
    "CMDBAdapter",
    "ConfigItem",
    "Transport",
    "FakeTransport",
    "RequestsTransport",
    # ITSM adapters
    "ITopAdapter",
    "FreshserviceAdapter",
    "ServiceNowAdapter",
    # CMDB adapters
    "NetBoxAdapter",
    "ITopCMDBAdapter",
    # registries
    "ITSM_ADAPTERS",
    "CMDB_ADAPTERS",
    "get_adapter",
    "get_cmdb_adapter",
]

ITSM_ADAPTERS: dict[str, type[ITSMAdapter]] = {
    "itop": ITopAdapter,
    "freshservice": FreshserviceAdapter,
    "servicenow": ServiceNowAdapter,
}

CMDB_ADAPTERS: dict[str, type[CMDBAdapter]] = {
    "netbox": NetBoxAdapter,
    "itop": ITopCMDBAdapter,
}


def get_adapter(vendor: str, **kw) -> Optional[ITSMAdapter]:
    """Return an ITSM adapter instance for the named vendor, or None if unknown."""
    cls = ITSM_ADAPTERS.get((vendor or "").lower())
    return cls(**kw) if cls else None


def get_cmdb_adapter(vendor: str, **kw) -> Optional[CMDBAdapter]:
    """Return a CMDB adapter instance for the named vendor, or None if unknown."""
    cls = CMDB_ADAPTERS.get((vendor or "").lower())
    return cls(**kw) if cls else None
