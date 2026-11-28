"""Canonical causal registry revision hash, without IO or runtime admission."""
from hashlib import sha256
from .contracts import canonical


def registry_transition_revision(previous_revision, command_id, state_body):
    return sha256(canonical(dict(previous_revision=previous_revision,
        causal_command_id=command_id,
        state_sha256=sha256(state_body.encode()).hexdigest())).encode()).hexdigest()
