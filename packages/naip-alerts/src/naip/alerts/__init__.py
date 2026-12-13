"""naip-alerts: pages and a dead-man's-switch heartbeat. No required dependencies.

    from naip.alerts import AlertManager, Severity

    alerts = AlertManager.from_env()
    alerts.send("disk", title="Disk almost full", severity=Severity.WARNING)

    from naip.alerts import HeartbeatClient

    with HeartbeatClient.from_env().track():
        run_job()
"""

from naip.alerts.channels import (
    Channel,
    CompositeChannel,
    ConsoleChannel,
    MemoryChannel,
    NtfyChannel,
    SlackWebhookChannel,
)
from naip.alerts.heartbeat import HeartbeatClient, HeartbeatResult
from naip.alerts.history import HistoryStore, InMemoryHistoryStore, JsonlHistoryStore
from naip.alerts.manager import AlertManager, QuietHours, Route, SendResult
from naip.alerts.model import Alert, AlertRecord, DeliveryResult, Severity

__all__ = ["Alert", "AlertManager", "AlertRecord", "Channel", "CompositeChannel", "ConsoleChannel",
           "DeliveryResult", "HeartbeatClient", "HeartbeatResult", "HistoryStore", "InMemoryHistoryStore",
           "JsonlHistoryStore", "MemoryChannel", "NtfyChannel", "QuietHours", "Route", "SendResult", "Severity",
           "SlackWebhookChannel"]
__version__ = "0.1.0"
