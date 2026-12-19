"""Display exact outbound text before exposing approval controls."""

from __future__ import annotations

import hashlib

REVIEW_FORMAT = "full_text_v1"


def split_review_text(content: str, limit: int = 3000) -> list[str]:
    """Telegram counts UTF-16 units; do not split astral characters or alter text."""
    if limit < 2:
        raise ValueError("Review chunk limit must be >=2")
    chunks, current, units = [], [], 0
    for character in content:
        width = 2 if ord(character) > 0xFFFF else 1
        if units + width > limit:
            chunks.append("".join(current))
            current, units = [], 0
        current.append(character)
        units += width
    if current:
        chunks.append("".join(current))
    return chunks


def review_parts(content: str, reference: str, heading: str) -> list[str]:
    """Plain-text bubbles of one review pack, in send order.

    The exact outbound body stays inside the «Точный текст» parts. A later
    delivery mark is appended to a copy of these strings and must not be folded
    back into ``content``.
    """
    if not isinstance(content, str) or not content.strip():
        raise ValueError("No outbound text to review")
    chunks = split_review_text(content)
    digest = hashlib.sha256(content.encode()).hexdigest()
    parts = list(split_review_text(heading))
    total = len(chunks)
    for number, chunk in enumerate(chunks, 1):
        parts.append(f"Точный текст • {reference} • часть {number}/{total}\n\n{chunk}")
    parts.append(
        f"Подтверждение • {reference}\n"
        f"Показан весь текст: {len(content)} символов, частей: {total}.\n"
        f"SHA-256: {digest}\n"
        "Одобрение относится к тексту и параметрам выше."
    )
    return parts


async def send_full_review(send, *, content: str, reference: str, heading: str, markup):
    parts = review_parts(content, reference, heading)
    # Plain text avoids HTML/Markdown normalization, broken escaping and truncation.
    for part in parts[:-1]:
        await send(part, parse_mode=None, reply_markup=None)
    return await send(parts[-1], parse_mode=None, reply_markup=markup)
