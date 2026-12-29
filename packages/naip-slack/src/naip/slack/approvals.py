"""Approve and Reject buttons bound to naip-agent-kit's `Approvals`.

    approvals = Approvals(store, notify=lambda p: post_dm(blocks=approval_blocks(p)), guarded={"payments.send"})
    bind_approvals(slack, approvals, run=lambda p: send_payment(p.payload), on_decide=store.save_decider)

A click carries the approval id in the button `value` and nothing else is read from it: the action runs from the
`Pending` the store returns. After the ack, `on_decide(approval_id, user_id)` runs, then `approvals.decide()`,
then one `chat.update` on the clicked message with the outcome. If `on_decide` raises, `decide()` isn't called.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from naip.agent_kit.approvals import Approvals, Pending
from naip.obs import get_logger
from naip.slack.confirm import confirm_context
from naip.slack.confirm import typed_confirm as _typed_confirm
from naip.slack.interactions import Interaction, SlackInteractions, guarded

_log = get_logger("naip.slack")

APPROVE_ACTION = "naip_approval_approve"
REJECT_ACTION = "naip_approval_reject"
APPROVE_TYPED_ACTION = "naip_approval_approve_typed"
SECTION_MAX = 3000          # Slack's limit for a section's text
_MAX_ID = 200               # approval ids are short; anything longer is not one of ours

DEFAULT_TEXT = {
    "executed": "Approved, and the action ran.",
    "failed": "Approved, but the action failed ({error}).",
    "rejected": "Rejected. Nothing ran.",
    "expired": "This request expired. Nothing ran.",
    "already_handled": "This request was already handled. Nothing ran this time.",
    "not_found": "Request not found. Nothing ran.",
    "not_recorded": "The decision wasn't recorded ({error}). Nothing ran; the request is still pending.",
    "error": "Something went wrong while deciding ({error}).",
}


def escape(text: str) -> str:
    """Slack's mrkdwn escaping: `&`, `<` and `>`, so `<!channel>` or `<url|link>` shows as text."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _cut(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    amp = cut.rfind("&")
    if amp > len(cut) - 5 and ";" not in cut[amp:]:   # don't leave half an entity (&amp; &lt; &gt;)
        cut = cut[:amp]
    return cut + "…"


def _button(action_id: str, value: str, text: str, style: str | None = None) -> dict:
    button: dict[str, Any] = {"type": "button", "action_id": action_id, "value": value,
                              "text": {"type": "plain_text", "text": text, "emoji": False}}
    if style:
        button["style"] = style
    return button


def approval_blocks(pending: Pending, *, approve_text: str = "Approve", reject_text: str = "Reject",
                    confirm: str | None = None, typed_confirm: str | None = None) -> list[dict]:
    """The blocks for an approval request: the escaped description and Approve and Reject buttons whose `value` is
    `pending.id` and nothing else. No payload field appears.

    `confirm`: text for Slack's own confirm dialog on Approve. `typed_confirm`: a phrase; Approve then opens the
    typed confirmation that `bind_approvals(..., typed_confirm=<the same phrase>)` registers. The phrase checked is
    always the registered one; without that registration the button does nothing."""
    approve_id = APPROVE_TYPED_ACTION if typed_confirm else APPROVE_ACTION
    approve = _button(approve_id, pending.id, approve_text, "primary")
    if confirm and not typed_confirm:
        approve["confirm"] = {"title": {"type": "plain_text", "text": "Are you sure?"},
                              "text": {"type": "plain_text", "text": confirm[:300]},
                              "confirm": {"type": "plain_text", "text": approve_text},
                              "deny": {"type": "plain_text", "text": "Cancel"}}
    reject = _button(REJECT_ACTION, pending.id, reject_text, "danger")
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": _cut(escape(pending.description), SECTION_MAX)}},
        {"type": "actions", "block_id": "naip_approval", "elements": [approve, reject]},
    ]


def bind_approvals(interactions: SlackInteractions, approvals: Approvals, *, run: Callable[[Pending], Any],
                   on_decide: Callable[[str, str], None] | None = None,
                   outcome_text: Callable[[dict], str] | None = None,
                   typed_confirm: str | None = None, typed_title: str = "Approve",
                   typed_prompt: str | None = None, typed_only: bool = False) -> None:
    """Register the Approve and Reject buttons of `approval_blocks`.

    After the ack: `on_decide(approval_id, user_id)` (the app records the decider), then
    `approvals.decide(approval_id, "approve" | "reject", run=run)`, then `chat.update` on the clicked message
    with `outcome_text(result)` or a default note. `result` is decide()'s dict, or {"status": "not_recorded",
    "approval_id", "error"} when `on_decide` raised (then decide() isn't called).

    `typed_confirm`: a phrase. Registers the typed Approve path (`approval_blocks(..., typed_confirm=...)`): the
    same steps run after a correct submission, with the submitting user and the approval id from the modal's
    `private_metadata`.

    `typed_only=True` (needs `typed_confirm`): the one-click Approve (`APPROVE_ACTION`) isn't registered, so a plain
    Approve button from `approval_blocks(pending)` gets the router's unknown-action reply and approves nothing."""
    if typed_only and not typed_confirm:
        raise ValueError("typed_only needs typed_confirm")

    def decide(approval_id: str, decision: Literal["approve", "reject"], user_id: str,
               channel_id: str | None, message_ts: str | None, action_id: str) -> None:
        result = _decide(approvals, approval_id, decision, user_id, run, on_decide, action_id)
        _log.info("slack approval %s: %s", action_id, result.get("status"))
        _update(interactions, action_id, channel_id, message_ts, result, outcome_text)

    def clicked(decision: Literal["approve", "reject"], action_id: str):
        def request(i: Interaction) -> tuple[None, Callable[[], None]]:
            return None, lambda: decide(i.value, decision, i.user_id, i.channel_id, i.message_ts, action_id)
        return request

    if not typed_only:
        interactions.register(APPROVE_ACTION, clicked("approve", APPROVE_ACTION))
    interactions.register(REJECT_ACTION, clicked("reject", REJECT_ACTION))
    if typed_confirm:
        def confirmed(i: Interaction) -> None:
            ctx = confirm_context(i)
            decide(ctx["value"] or "", "approve", i.user_id, ctx["channel_id"], ctx["message_ts"],
                   APPROVE_TYPED_ACTION)
        _typed_confirm(interactions, APPROVE_TYPED_ACTION, phrase=typed_confirm, title=typed_title,
                       prompt=typed_prompt or f"Type {typed_confirm} to approve.", run=confirmed)


def _decide(approvals: Approvals, approval_id: str, decision: Literal["approve", "reject"], user_id: str,
            run: Callable[[Pending], Any], on_decide: Callable[[str, str], None] | None, action_id: str) -> dict:
    if not approval_id or len(approval_id) > _MAX_ID:
        return {"status": "not_found", "approval_id": ""}
    if on_decide is not None:
        try:
            on_decide(approval_id, user_id)
        except Exception as e:  # noqa: BLE001 - no decider on record, so no decision; logged by type only
            _log.warning("slack on_decide failed for %s (%s)", action_id, type(e).__name__)
            return {"status": "not_recorded", "approval_id": approval_id, "error": type(e).__name__}
    try:
        return approvals.decide(approval_id, decision, run=run)
    except Exception as e:  # noqa: BLE001 - a store failure; logged by type only
        _log.warning("slack approvals.decide failed for %s (%s)", action_id, type(e).__name__)
        return {"status": "error", "approval_id": approval_id, "error": type(e).__name__}


def _default_text(result: dict) -> str:
    status = result.get("status")
    template = DEFAULT_TEXT.get(status if isinstance(status, str) else "", DEFAULT_TEXT["error"])
    error = result.get("error")
    return template.format(error=error if isinstance(error, str) else "unknown")


def _update(interactions: SlackInteractions, action_id: str, channel_id: str | None, message_ts: str | None,
            result: dict, outcome_text: Callable[[dict], str] | None) -> None:
    if not channel_id or not message_ts:
        return
    text = None
    if outcome_text is not None:
        try:
            text = outcome_text(dict(result))
        except Exception as e:  # noqa: BLE001 - fall back to the default note; logged by type only
            _log.warning("slack outcome_text failed for %s (%s)", action_id, type(e).__name__)
    if not isinstance(text, str) or not text:
        text = _default_text(result)
    text = _cut(escape(text), SECTION_MAX)
    guarded(action_id, "chat.update", lambda: interactions.api.call("chat.update", {
        "channel": channel_id, "ts": message_ts, "text": text,
        "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": text}}],
    }))()
