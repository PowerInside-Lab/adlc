"""Check the structure of native operator questions before presentation."""

from __future__ import annotations

from typing import Any

QUESTION_TOOLS = frozenset({"AskUserQuestion", "request_user_input"})
RECOMMENDED = " (Recommended)"


def validate(payload: dict[str, Any]) -> str:
    """Return the first violated rule, or an empty string for an allowed call.

    Unrelated tools pass unchanged. Matched malformed input is refused, because
    an unreadable question cannot supply the required visible decision.
    """
    tool = payload.get("tool_name")
    if not isinstance(tool, str) or tool not in QUESTION_TOOLS:
        return ""
    given = payload.get("tool_input")
    if not isinstance(given, dict):
        return "question input must be an object"
    questions = given.get("questions")
    if not isinstance(questions, list):
        return "questions must be an array"
    if len(questions) != 1:
        return f"one question required; measured {len(questions)}"
    question = questions[0]
    if not isinstance(question, dict):
        return "question must be an object"
    for key in ("header", "question"):
        value = question.get(key)
        if not isinstance(value, str) or not value.strip():
            return f"question {key} must be nonempty text"
    options = question.get("options")
    if not isinstance(options, list) or not 2 <= len(options) <= 3:
        return "question requires two or three options"
    labels: list[str] = []
    for option in options:
        if not isinstance(option, dict):
            return "option must be an object"
        for key in ("label", "description"):
            value = option.get(key)
            if not isinstance(value, str) or not value.strip():
                return f"option {key} must be nonempty text"
        labels.append(option["label"])
    recommended = [
        label[: -len(RECOMMENDED)] for label in labels if label.endswith(RECOMMENDED)
    ]
    if len(recommended) > 1:
        return f"at most one recommended option; measured {len(recommended)}"
    return ""
