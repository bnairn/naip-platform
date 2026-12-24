"""A typed confirmation for dangerous operations: a button opens a modal, and the operation runs only when the
exact phrase is typed.

    typed_confirm(slack, "resume", phrase="RESUME", title="Resume", prompt="Type RESUME to resume.",
                  run=lambda i: resume(by=i.user_id))
    blocks = [{"type": "actions", "elements": [confirm_button("resume", value="", text="Resume")]}]

The phrase and the operation come from this registration. The modal's `private_metadata` carries only the
button's value and the message to update (`confirm_context`), and never selects the phrase or the operation.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from naip.obs import get_logger
from naip.slack.interactions import Interaction, SlackInteractions, guarded

_log = get_logger("naip.slack")

BLOCK_ID = "naip_confirm"
INPUT_ID = "phrase"
CALLBACK_PREFIX = "naip_confirm:"
_TITLE_MAX = 24   # Slack's limit for a modal title


def callback_id(action_id: str) -> str:
    """The modal's callback_id for the typed confirmation registered on `action_id`."""
    return CALLBACK_PREFIX + action_id


def confirm_button(action_id: str, value: str, text: str) -> dict:
    """A button that opens the typed confirmation registered on `action_id`. `value` is passed to the modal."""
    return {"type": "button", "action_id": action_id, "value": value,
            "text": {"type": "plain_text", "text": text, "emoji": False}}


def confirm_context(interaction: Interaction) -> dict[str, str | None]:
    """From a typed-confirm submission: the clicked button's `value` and the message it was on (`channel_id`,
    `message_ts`). Missing or unreadable metadata gives empty values."""
    try:
        meta = json.loads(interaction.private_metadata or "")
    except ValueError:
        meta = None
    meta = meta if isinstance(meta, dict) else {}

    def text(key: str) -> str | None:
        v = meta.get(key)
        return v if isinstance(v, str) and v else None
    return {"value": text("value") or "", "channel_id": text("channel"), "message_ts": text("ts")}


def typed_text(interaction: Interaction) -> str:
    state = interaction.view_state or {}
    block = state.get(BLOCK_ID) if isinstance(state, dict) else None
    entry = block.get(INPUT_ID) if isinstance(block, dict) else None
    value = entry.get("value") if isinstance(entry, dict) else None
    return value if isinstance(value, str) else ""


def typed_confirm(interactions: SlackInteractions, action_id: str, *, phrase: str, title: str,
                  prompt: str, run: Callable[[Interaction], None]) -> None:
    """Make the button `action_id` open a modal that asks for `phrase` (exact, case-sensitive, surrounding spaces
    allowed). A correct submission answers `clear` and runs `run(submission)` after the ack; a wrong one answers
    `errors`, keeps the modal open and runs nothing.

    `views.open` is called on the request (a trigger_id lasts 3 s) with the interactions' `request_timeout_s`. If
    it fails or times out, the click answers 200, nothing runs, and the action id and exception type are logged."""
    if not isinstance(phrase, str) or not phrase.strip() or phrase != phrase.strip():
        raise ValueError("phrase must be non-empty, without surrounding spaces")
    if not title or len(title) > _TITLE_MAX:
        raise ValueError(f"title must be 1 to {_TITLE_MAX} characters (Slack's modal title limit)")
    modal_id = callback_id(action_id)

    def open_modal(i: Interaction) -> tuple[None, None]:
        if not i.trigger_id:
            _log.info("slack typed confirm for %s ignored: no trigger_id", action_id)
            return None, None
        meta = json.dumps({"value": i.value, "channel": i.channel_id, "ts": i.message_ts})
        view = {
            "type": "modal", "callback_id": modal_id, "private_metadata": meta,
            "title": {"type": "plain_text", "text": title},
            "submit": {"type": "plain_text", "text": "Confirm"},
            "close": {"type": "plain_text", "text": "Cancel"},
            "blocks": [{"type": "input", "block_id": BLOCK_ID,
                        "label": {"type": "plain_text", "text": prompt[:2000]},
                        "element": {"type": "plain_text_input", "action_id": INPUT_ID}}],
        }
        try:
            interactions.api.call("views.open", {"trigger_id": i.trigger_id, "view": view},
                                  timeout=interactions.request_timeout_s)
        except Exception as e:  # noqa: BLE001 - answer 200 and run nothing; logged by type only
            _log.warning("slack views.open failed for %s (%s)", action_id, type(e).__name__)
        return None, None

    def submitted(i: Interaction) -> tuple[dict, Callable[[], None] | None]:
        if typed_text(i).strip() != phrase:
            _log.info("slack typed confirm for %s: wrong phrase", action_id)
            return {"response_action": "errors", "errors": {BLOCK_ID: f"Type {phrase} exactly to confirm."}}, None
        _log.info("slack typed confirm for %s: confirmed", action_id)
        return {"response_action": "clear"}, guarded(action_id, "typed-confirm run", lambda: run(i))

    interactions.register(action_id, open_modal)
    interactions.register(modal_id, submitted)
