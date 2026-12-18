from __future__ import annotations

import html
import re

_PLACEHOLDER_RE = re.compile(r"\x00TG(\d+)\x00")
_FENCED_CODE_RE = re.compile(r"```[^\n`]*\n?(.*?)(?:```|\Z)", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_LINK_RE = re.compile(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")
_BULLET_RE = re.compile(r"^(\s*)[-*+]\s+(.+)$")
_HORIZONTAL_RULE_RE = re.compile(r"^\s*([-*_])(?:\s*\1){2,}\s*$")
_BLOCKQUOTE_RE = re.compile(r"^&gt;\s?(.*)$")
_CHECKBOX_RE = re.compile(r"^\[( |x|X)\]\s+")
_HTML_TOKEN_RE = re.compile(r"<[^>]+>|&[a-zA-Z#0-9]+;|\s+|[^\s<&]+")


def _format_inline(text: str) -> str:
    text = re.sub(r"\*\*\*(?=\S)([^\n]+?)(?<=\S)\*\*\*", r"<b><i>\1</i></b>", text)
    text = re.sub(r"\*\*(?=\S)([^\n]+?)(?<=\S)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"__(?=\S)([^\n]+?)(?<=\S)__", r"<b>\1</b>", text)
    text = re.sub(r"~~(?=\S)([^\n]+?)(?<=\S)~~", r"<s>\1</s>", text)
    text = re.sub(r"(?<!\*)\*(?!\*)(?=\S)([^\n]+?)(?<=\S)\*(?!\*)", r"<i>\1</i>", text)
    text = re.sub(r"(?<![\w])_(?!_)(?=\S)([^\n]+?)(?<=\S)_(?![\w])", r"<i>\1</i>", text)
    return text


def _format_blocks(text: str) -> str:
    lines = text.split("\n")
    result: list[str] = []
    quote: list[str] = []

    def flush_quote() -> None:
        if quote:
            result.append("<blockquote>" + "\n".join(quote) + "</blockquote>")
            quote.clear()

    for line in lines:
        quote_match = _BLOCKQUOTE_RE.match(line)
        if quote_match:
            quote.append(quote_match.group(1))
            continue

        flush_quote()

        heading = _HEADING_RE.match(line)
        if heading:
            result.append(f"<b>{heading.group(1)}</b>")
            continue

        if _HORIZONTAL_RULE_RE.match(line):
            result.append("────────")
            continue

        bullet = _BULLET_RE.match(line)
        if bullet:
            body = bullet.group(2)
            body = _CHECKBOX_RE.sub(
                lambda m: "☑ " if m.group(1).lower() == "x" else "☐ ",
                body,
            )
            result.append(f"{bullet.group(1)}• {body}")
            continue

        result.append(line)

    flush_quote()
    return "\n".join(result)


def markdown_to_telegram_html(text: str) -> str:
    """Convert the GitHub-style Markdown from the agent into Telegram HTML."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    placeholders: list[str] = []

    def stash(fragment: str) -> str:
        token = f"\x00TG{len(placeholders)}\x00"
        placeholders.append(fragment)
        return token

    def replace_fenced_code(match: re.Match[str]) -> str:
        return stash(f"<pre>{html.escape(match.group(1).strip(chr(10)))}</pre>")

    text = _FENCED_CODE_RE.sub(replace_fenced_code, text)
    text = html.escape(text)

    def replace_inline_code(match: re.Match[str]) -> str:
        return stash(f"<code>{match.group(1)}</code>")

    text = _INLINE_CODE_RE.sub(replace_inline_code, text)

    def replace_link(match: re.Match[str]) -> str:
        label = _format_inline(match.group(1))
        return stash(f'<a href="{match.group(2)}">{label}</a>')

    text = _LINK_RE.sub(replace_link, text)
    text = _format_blocks(text)
    text = _format_inline(text)

    for _ in range(len(placeholders) + 1):
        restored = _PLACEHOLDER_RE.sub(
            lambda m: placeholders[int(m.group(1))],
            text,
        )
        if restored == text:
            break
        text = restored

    return text


def split_telegram_messages(text: str, limit: int = 4096) -> list[str]:
    """Split HTML into Telegram-sized chunks, keeping tags balanced."""
    if len(text) <= limit:
        return [text]

    parts: list[str] = []
    stack: list[tuple[str, str]] = []
    current = ""

    def closing_tags() -> str:
        return "".join(f"</{name}>" for name, _ in reversed(stack))

    def flush() -> None:
        nonlocal current
        if current:
            parts.append(current + closing_tags())
            current = "".join(open_tag for _, open_tag in stack)

    def append_text(piece: str) -> None:
        nonlocal current
        while piece:
            closing = closing_tags()
            available = limit - len(current) - len(closing)
            if available <= 0:
                flush()
                closing = closing_tags()
                available = limit - len(current) - len(closing)
            if len(piece) <= available:
                current += piece
                return
            current += piece[:available]
            piece = piece[available:]
            flush()

    for token in _HTML_TOKEN_RE.findall(text):
        if token.startswith("<") and token.endswith(">"):
            if len(current) + len(token) + len(closing_tags()) > limit:
                flush()
            if token.startswith("</"):
                name = token[2:-1].split(None, 1)[0].rstrip(">").lower()
                for index in range(len(stack) - 1, -1, -1):
                    if stack[index][0] == name:
                        del stack[index:]
                        break
            elif not token.startswith("<!") and not token.endswith("/>"):
                name = token[1:-1].split(None, 1)[0].rstrip("/").lower()
                stack.append((name, token))
            current += token
        elif token.startswith("&") and token.endswith(";"):
            if len(current) + len(token) + len(closing_tags()) > limit:
                flush()
            current += token
        else:
            append_text(token)

    if current:
        parts.append(current + closing_tags())
    return [part for part in parts if part]
