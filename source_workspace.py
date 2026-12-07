"""Project the active workspace uploads or isolated demo into existing logistics views."""

import os

from dotenv import dotenv_values

from backend_workspace import MonitoringSelection, WorkspaceService, WorkspaceError, ShipmentRow, ShipmentsView
from schedule_monitor import EtaHistory
from safecube_client import SANDBOX_NUMBERS
from source_catalog import LedgerUnavailable, SOURCE_LABELS
from source_tools import WorkspaceTools


class DynamicWorkspace(WorkspaceService):
    def __init__(self, profile, generation):
        self.profile, self.generation = profile, generation
        from backend_workspace import _ENV_FILE
        configured = os.environ.get("SAFECUBE_API_KEY") or dotenv_values(_ENV_FILE, interpolate=False).get("SAFECUBE_API_KEY")
        super().__init__(config={"SAFECUBE_API_KEY": configured}, mapping_loader=lambda: {},
                         history=self.eta_history(), tools_factory=self.tool_session, allow_legacy_binding=False)
        self._state("shared_ledger", "not_connected", "Upload a Shipment Ledger in Data Sources.")
        self._state("personal_tracker", "not_connected", "Upload a Container Tracker or a ledger with container numbers.")
        self._state("excel_upload", "configured", "Upload XLSX or CSV from Data Sources.")

    def eta_history(self):
        return EtaHistory(self.profile.path / f"eta-{self.generation}.json")

    def tool_session(self, generation=None):
        generation = self.generation if generation is None else generation
        return WorkspaceTools(
            lambda: self.profile.business_snapshot(generation),
            source_metadata=lambda: self.profile.agent_source_metadata(generation),
            query_inventory=(lambda: self.profile.query_inventory(generation))
            if hasattr(self.profile, "query_inventory") else None,
            sandbox_configured=self._safecube_configured,
            history=EtaHistory(self.profile.path / f"eta-{generation}.json"),
        )

    def note_chat(self, blocks, safecube_requests):
        ledger = next((block.provenance for block in blocks if getattr(block, "provenance", None) is not None
                       and block.provenance.environment == "ledger"), None)
        if ledger is not None:
            # "ledger" is a response provenance category, not proof a By SKU source exists.
            # Verify source roles directly; a tracker-only inventory must not mark By SKU connected.
            try:
                roles = self.profile.agent_source_metadata(self.generation)
            except LedgerUnavailable:
                roles = ()
            # Opt-in Feishu sources are not re-read from the HTTP event loop just to update a badge.
            if roles and not any(source["kind"] == "feishu" for source in roles):
                self.check_sources()
        if safecube_requests and any(getattr(block, "type", None) == "container" and
                                     block.provenance.environment == "sandbox" and
                                     block.data_status in {"ok", "no_data"} for block in blocks):
            self._safecube_state(True)

    def check_sources(self):
        try:
            data = self.profile.business_snapshot(self.generation)
        except LedgerUnavailable:
            return self.sources()
        for source, ident in ((data.ledger, "shared_ledger"), (data.tracker, "personal_tracker")):
            if source:
                self._state(ident, "connected", SOURCE_LABELS[source.kind])
        return self.sources()

    def shipments(self):
        def view(status, detail, rows=None):
            state = self._state("personal_tracker", status, detail)
            return ShipmentsView(status=status, detail=detail, shipments=rows or [], checked_at=state.checked_at)

        try:
            data = self.profile.business_snapshot(self.generation)
        except LedgerUnavailable:
            return view("error", "The selected data changed or could not be read.")
        if not data.ledger and not data.tracker and getattr(data, "source_metadata", ()):
            return view("error", "The selected data could not be read.")
        if not data.ledger and not data.tracker:
            return view("not_connected", "Upload a Container Tracker or a Shipment Ledger with container numbers.")
        rows = []
        for number, record in data.inventory.items():
            fields = {key: self._clean(record[key]) for key in ShipmentRow.model_fields
                      if key not in ("sandbox_query_number", "transport_data_environment") and record.get(key) is not None}
            row = ShipmentRow(**fields, sandbox_query_number=number if number in SANDBOX_NUMBERS and
                              not record["has_conflict"] and not record["multiple_movements"] else None,
                              transport_data_environment="sandbox" if self.profile.demo_enabled or
                              number in SANDBOX_NUMBERS else "unverified")
            rows.append(row)
        return view("connected", "Imported container view. Stored values are not a live carrier update.", rows)

    def monitoring_rows(self, inventory):
        try:
            selected = set(self.profile.monitoring_selection(self.generation))
        except LedgerUnavailable:
            return []
        return [row for row in inventory.shipments if row.container_number in selected]

    def monitoring(self, sandbox_number=None):
        result = super().monitoring(sandbox_number)
        if sandbox_number is None and result.status == "connected":
            result.detail = ("Only your explicitly selected containers are monitored. No background polling is running."
                             if result.targets else "Select containers to monitor. No containers were added automatically.")
        return result

    def set_monitoring_targets(self, numbers):
        try:
            selected = self.profile.select_monitoring(self.generation, numbers)
        except LedgerUnavailable:
            raise WorkspaceError(409, "source_changed", "The selected data changed; select the containers again.") from None
        return MonitoringSelection(container_numbers=selected)

    def tracking(self, request, monitor=False):
        if monitor and request.scope == "personal":
            try:
                selected = self.profile.monitoring_selection(self.generation)
            except LedgerUnavailable:
                raise WorkspaceError(409, "source_changed", "The source has changed. Select monitoring targets again.") from None
            if request.container_number.upper() not in selected:
                raise WorkspaceError(404, "container_not_monitored", "Select this container before refreshing its monitoring history.")
        return super().tracking(request, monitor)
