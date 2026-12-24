"""Slack interactive requests for naip apps: a signature check, an allowed-user check, work before and after the
ack, and typed confirmations.

    from naip.slack import SlackInteractions, WebApi, typed_confirm

    slack = SlackInteractions(signing_secret=secret, allowed_users={"U123"}, api=WebApi(token))
    slack.on_action("stop", before_ack=set_stop_flag, after_ack=finish_stop)

Framework adapter: `naip.slack.starlette` (extra `[starlette]`). Approve/Reject bound to naip-agent-kit's
`Approvals`: `naip.slack.approvals`. Test helpers: `naip.slack.testing`.

This module imports no web framework and not naip-agent-kit, so a Slack route imports fast.
"""

from naip.slack.api import SlackApi, SlackApiError, WebApi
from naip.slack.confirm import confirm_button, confirm_context, typed_confirm
from naip.slack.interactions import Interaction, Reply, SlackInteractions, start_daemon_thread
from naip.slack.signature import verify_request

__all__ = ["Interaction", "Reply", "SlackApi", "SlackApiError", "SlackInteractions", "WebApi", "confirm_button",
           "confirm_context", "start_daemon_thread", "typed_confirm", "verify_request"]

__version__ = "0.1.0"
