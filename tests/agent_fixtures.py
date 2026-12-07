"""Routing fixture for older tests that script only the native business-tool phase."""

from agent_dialogue import DialogueIntent


def preclassified_business(*_args, **_kwargs):
    return DialogueIntent("business")
