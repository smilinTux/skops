"""itsm/port.py — the ITSM + CMDB ports (ports/adapters), leveled L1-L3.

Two clean interfaces every external ITSM/CMDB system plugs into. They mirror the
shape established by `skops.monitoring.port` exactly (ABC + normalized dataclass +
enum), so the whole ops platform speaks one vocabulary regardless of vendor.

    ITSMAdapter.parse_tickets(payload) -> list[ITSMTicket]
    CMDBAdapter.parse_cis(payload)     -> list[ConfigItem]

An `ITSMTicket` is the normalized, vendor-agnostic shape for an incident / change
/ problem living in an EXTERNAL ITSM (iTop, Freshservice, ServiceNow). The ingest
layer maps actionable open tickets ↔ skops' internal `itil_flow` records.

A `ConfigItem` is the normalized shape for an EXTERNAL config item (NetBox device,
iTop FunctionalCI). The ingest layer feeds these into the internal AGE-graph CMDB
(`skops.cmdb_sync`) — it does NOT duplicate the graph logic, it normalizes and
hands off.

Levels (per the itil-architecture design doc):
    L1-2  NetBox        (CMDB / DCIM-IPAM)
    L2    iTop          (self-hosted ITIL + CMDB)
    L3    Freshservice  (SaaS ITSM)
    L3    ServiceNow    (enterprise ITSM)

Design rule (matches monitoring/cmdb_sync): adapters parse FIXTURE/sample payloads
standalone — NO live iTop/Freshservice/ServiceNow/NetBox server required. Network
access (when used live) goes through an INJECTED transport callable, never a
hardcoded `requests` call, so tests pass a fake.
"""

from __future__ import annotations

import enum
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable, Optional


# ---------------------------------------------------------------------------
# Normalized enums
# ---------------------------------------------------------------------------

class TicketKind(str, enum.Enum):
    """What kind of ITIL record an external ticket maps to."""

    INCIDENT = "incident"
    CHANGE = "change"
    PROBLEM = "problem"
    REQUEST = "request"  # service request — informational, never auto-creates ITIL


class TicketState(str, enum.Enum):
    """Normalized lifecycle state, vendor-agnostic.

    OPEN/IN_PROGRESS tickets are "live" (a candidate for sync into itil_flow);
    RESOLVED/CLOSED are terminal and do NOT create new internal records.
    """

    OPEN = "open"
    IN_PROGRESS = "in_progress"
    RESOLVED = "resolved"
    CLOSED = "closed"
    UNKNOWN = "unknown"


# Map normalized vendor priority (P1..P4) → ITIL incident severity (sev1..sev4).
_PRIORITY_TO_ITIL: dict[str, str] = {
    "P1": "sev1",
    "P2": "sev2",
    "P3": "sev3",
    "P4": "sev4",
}


# ---------------------------------------------------------------------------
# ITSM port
# ---------------------------------------------------------------------------

@dataclass
class ITSMTicket:
    """Normalized external ITSM ticket — the common shape every adapter emits.

    Attributes:
        source:   Originating adapter ("itop" / "freshservice" / "servicenow").
        ref:      Vendor reference / number (e.g. "R-000042", "INC0012345").
        kind:     Normalized TicketKind (incident / change / problem / request).
        title:    Short summary.
        ci:       Affected configuration item / service.
        state:    Normalized TicketState.
        priority: Normalized "P1".."P4" (P1 = most urgent).
        description: Longer body text.
        raw:      Original per-ticket payload (audit / debugging).
    """

    source: str
    ref: str
    kind: TicketKind
    title: str
    ci: str = ""
    state: TicketState = TicketState.UNKNOWN
    priority: str = "P3"
    description: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def is_open(self) -> bool:
        """Live tickets (OPEN / IN_PROGRESS) are sync candidates."""
        return self.state in (TicketState.OPEN, TicketState.IN_PROGRESS)

    @property
    def is_actionable(self) -> bool:
        """Only OPEN incidents create internal ITIL incidents.

        Changes/problems are surfaced and can be synced explicitly, but only an
        open INCIDENT auto-opens an internal incident (mirrors monitoring: avoid
        spawning ITIL records for service requests or terminal tickets).
        """
        return self.is_open and self.kind == TicketKind.INCIDENT

    @property
    def dedup_key(self) -> str:
        """Stable key for ingest dedup.

        Keys on source+ref (the vendor's stable id) so repeated syncs of the same
        external ticket collapse to ONE internal record — same gating pattern as
        monitoring's IngestState ledger.
        """
        return f"{self.source}:{self.ref}"

    @property
    def itil_severity(self) -> str:
        return _PRIORITY_TO_ITIL.get(self.priority, "sev3")

    def to_incident_kwargs(self) -> dict[str, Any]:
        """Translate an open incident ticket into ITILManager.create_incident kwargs."""
        title = f"{self.ref}: {self.title}"[:100] or f"{self.ref} (external)"
        return {
            "title": title,
            "severity": self.itil_severity,
            "source": f"itsm:{self.source}",
            "affected_services": [self.ci] if self.ci else [],
            "impact": f"[{self.source}/{self.ref}] {self.title}: {self.description}"[:500],
            "tags": ["skops-itsm", self.source, self.kind.value],
        }


class ITSMAdapter(ABC):
    """The ITSM port. Each external ITSM is an adapter implementing parse_tickets().

    Adapters that can talk to a live server accept an injected `transport`
    callable (see HTTPTransport) so tests pass a fake; they NEVER hardcode a
    requests call. The `fetch()` default uses the transport to pull a payload,
    then delegates to parse_tickets() — parse_tickets() alone is enough for
    standalone fixture-based testing.
    """

    #: Adapter identifier, stamped onto every emitted ticket's `source`.
    source: str = "itsm"

    def __init__(self, transport: Optional["Transport"] = None,
                 base_url: str = "", token: str = "") -> None:
        self.transport = transport
        self.base_url = base_url.rstrip("/")
        self.token = token

    @abstractmethod
    def parse_tickets(self, payload: Any) -> list[ITSMTicket]:
        """Normalize a vendor payload into ITSMTickets.

        Must degrade gracefully — malformed/garbage payloads return [] rather
        than raising, so a bad poll never crashes the ingest sweep.
        """
        raise NotImplementedError

    def fetch(self) -> list[ITSMTicket]:
        """Pull tickets from a live server via the injected transport, then parse.

        Subclasses may override to build the right request (path/method/body).
        Base implementation expects a JSON GET against `self.base_url`.
        """
        if self.transport is None:
            raise RuntimeError(f"{self.source}: no transport injected (live fetch unavailable)")
        payload = self.transport.get(self.base_url, token=self.token)
        return self.parse_tickets(payload)


# ---------------------------------------------------------------------------
# CMDB port
# ---------------------------------------------------------------------------

@dataclass
class ConfigItem:
    """Normalized external config item — fed into the internal AGE-graph CMDB.

    Maps onto the internal CI shape used by `skops.cmdb_sync._merge_node`
    ("Host" / "Service" nodes). The ingest layer turns each ConfigItem into a
    merge against the AGE graph; this dataclass never touches the graph itself.

    Attributes:
        source:   Originating adapter ("netbox" / "itop").
        name:     CI name (the graph node's `name` — the merge key).
        ci_type:  Normalized graph label ("Host" / "Service").
        status:   Lifecycle status ("active" / "offline" / ...).
        ip:       Primary IP (devices), if any.
        role:     Role / function.
        attrs:    Extra normalized properties to stamp onto the node.
        raw:      Original payload (audit / debugging).
    """

    source: str
    name: str
    ci_type: str = "Host"
    status: str = "unknown"
    ip: str = ""
    role: str = ""
    attrs: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def dedup_key(self) -> str:
        """Stable merge/dedup key — source+name (CMDB merges by name)."""
        return f"{self.source}:{self.ci_type}:{self.name}"

    def to_node_props(self) -> dict[str, Any]:
        """Translate to props for cmdb_sync._merge_node (the AGE graph node)."""
        props: dict[str, Any] = {
            "name": self.name,
            "status": self.status,
            "source": f"cmdb:{self.source}",
        }
        if self.ip:
            props["ip"] = self.ip
        if self.role:
            props["role"] = self.role
        for k, v in self.attrs.items():
            if k not in props and v not in (None, ""):
                props[k] = v
        return props


class CMDBAdapter(ABC):
    """The CMDB port. Each external CMDB is an adapter implementing parse_cis()."""

    #: Adapter identifier, stamped onto every emitted CI's `source`.
    source: str = "cmdb"

    def __init__(self, transport: Optional["Transport"] = None,
                 base_url: str = "", token: str = "") -> None:
        self.transport = transport
        self.base_url = base_url.rstrip("/")
        self.token = token

    @abstractmethod
    def parse_cis(self, payload: Any) -> list[ConfigItem]:
        """Normalize a vendor CMDB payload into ConfigItems (graceful on garbage)."""
        raise NotImplementedError

    def fetch(self) -> list[ConfigItem]:
        if self.transport is None:
            raise RuntimeError(f"{self.source}: no transport injected (live fetch unavailable)")
        payload = self.transport.get(self.base_url, token=self.token)
        return self.parse_cis(payload)


# ---------------------------------------------------------------------------
# Transport (injected — tests pass a fake; live uses requests)
# ---------------------------------------------------------------------------

class Transport(ABC):
    """Minimal HTTP transport seam. Adapters depend on THIS, not on requests."""

    @abstractmethod
    def get(self, url: str, token: str = "", **kw) -> Any:
        raise NotImplementedError

    def post(self, url: str, body: Any = None, token: str = "", **kw) -> Any:  # pragma: no cover
        raise NotImplementedError


class FakeTransport(Transport):
    """Test transport — returns a canned payload regardless of URL.

    Lets adapter.fetch() be exercised without a live server: pass the payload a
    fixture would return. Records the last url/token for assertions.
    """

    def __init__(self, payload: Any) -> None:
        self.payload = payload
        self.last_url: str = ""
        self.last_token: str = ""

    def get(self, url: str, token: str = "", **kw) -> Any:
        self.last_url = url
        self.last_token = token
        return self.payload

    def post(self, url: str, body: Any = None, token: str = "", **kw) -> Any:
        self.last_url = url
        self.last_token = token
        return self.payload


class RequestsTransport(Transport):  # pragma: no cover - exercised only live
    """Live transport backed by `requests`. Never imported in tests."""

    def __init__(self, timeout: float = 15.0) -> None:
        self.timeout = timeout

    def get(self, url: str, token: str = "", **kw) -> Any:
        import requests
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = token
        resp = requests.get(url, headers=headers, timeout=self.timeout, **kw)
        resp.raise_for_status()
        return resp.json()

    def post(self, url: str, body: Any = None, token: str = "", **kw) -> Any:
        import requests
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if token:
            headers["Authorization"] = token
        resp = requests.post(url, json=body, headers=headers, timeout=self.timeout, **kw)
        resp.raise_for_status()
        return resp.json()
