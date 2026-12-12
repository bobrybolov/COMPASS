"""UI messages keep their source text until a presentation boundary renders them."""

from __future__ import annotations

from typing import Callable
from html import escape


Translate = Callable[[str], str]


def render(value, translate: Translate):
    if isinstance(value, UiText):
        return value.render(translate)
    if isinstance(value, list):
        return [render(item, translate) for item in value]
    if isinstance(value, tuple):
        return tuple(render(item, translate) for item in value)
    return value


def has_message(value):
    if isinstance(value, UiText):
        return True
    if isinstance(value, (list, tuple)):
        return any(has_message(item) for item in value)
    return False


class UiText(str):
    """An immutable string with a translation recipe for the local GUI process.

    Its ordinary value, comparisons, JSON representation and wire format remain
    the source text. Use render() only when displaying a message.
    """

    def __new__(cls, value, operation="literal", parts=()):
        result = super().__new__(cls, value)
        result.operation = operation
        result.parts = parts
        return result

    def __reduce_ex__(self, protocol):
        return str, (str(self),)

    def render(self, translate: Translate):
        if self.operation == "literal":
            return translate(str(self))
        if self.operation == "format":
            template, args, kwargs = self.parts
            return render(template, translate).format(
                *render(args, translate), **{k: render(v, translate) for k, v in kwargs.items()}
            )
        if self.operation == "percent":
            template, args = self.parts
            values = ({k: render(v, translate) for k, v in args.items()}
                      if isinstance(args, dict) else render(args, translate))
            return render(template, translate) % values
        if self.operation == "escape":
            return escape(render(self.parts[0], translate))
        separator, values = self.parts
        return render(separator, translate).join(render(values, translate))

    def format(self, *args, **kwargs):
        return UiText(str.format(self, *args, **kwargs), "format", (self, args, kwargs))

    def format_map(self, values):
        return self.format(**values)

    def __mod__(self, values):
        return UiText(str.__mod__(self, values), "percent", (self, values))

    def __add__(self, other):
        if isinstance(other, str):
            return join_text("", (self, other))
        return NotImplemented

    def __radd__(self, other):
        if isinstance(other, str):
            return join_text("", (other, self))
        return NotImplemented

    def join(self, values):
        return join_text(self, values)


def ui(source: str, *values):
    """Mark a source literal or format a marked template with runtime values."""
    message = UiText(source)
    return message.format(*values) if values else message


def join_text(separator, values):
    """Join a UI message without losing translations of its parts."""
    values = tuple(values)
    source = str.join(separator, values)
    if isinstance(separator, UiText) or has_message(values):
        return UiText(source, "join", (separator, values))
    return source


def diagnostic(value):
    """Project a COMPASS diagnostic without changing the exception or log."""
    if isinstance(value, BaseException):
        source = value.args[0] if len(value.args) == 1 and isinstance(value.args[0], str) else str(value)
        return source if isinstance(source, UiText) else ui(source)
    return value if isinstance(value, UiText) else ui(str(value))


def escape_text(value):
    """Escape both the source and its translation at an HTML boundary."""
    text = escape(str(value))
    return UiText(text, "escape", (value,)) if isinstance(value, UiText) else text
