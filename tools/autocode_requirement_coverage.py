"""Match verified requirement quotes and explicitly ignored whole statements."""

import re

_BLOCKQUOTE_PREFIX = re.compile(r"(?m)^[ \t]*(?:>[ \t]?)+")


def unquote_markdown(text):
    """Strip leading Markdown blockquote prefixes (single or nested) per line."""
    return _BLOCKQUOTE_PREFIX.sub("", str(text or ""))


def requirement_coverage_text(text):
    """Ignore Markdown blockquote prefixes, list markers and line-wrap whitespace when comparing verified quotes."""
    stripped = re.sub(r"(?m)^[ \t]*(?:[-*+]|\d+[.)])[ \t]+", "", unquote_markdown(text))
    return " ".join(stripped.split())


def missing_sentences(sentences, verified_quotes, ignored_statements):
    """A truncated quote or an ignored fragment cannot discharge a longer requirement sentence."""
    quotes = [requirement_coverage_text(text) for text in verified_quotes]
    ignored = [requirement_coverage_text(text) for text in ignored_statements]
    missing = []
    for sentence in sentences:
        normalized = requirement_coverage_text(sentence)
        if any(quote and (normalized in quote or normalized.removesuffix(".") == quote) for quote in quotes):
            continue
        # A whole ignored statement may include an explanation after its text.
        # The scanner adds a final period to substantive Markdown headings.
        if any(text and (normalized in text or normalized.removesuffix(".") == text) for text in ignored):
            continue
        missing.append(sentence)
    return missing
