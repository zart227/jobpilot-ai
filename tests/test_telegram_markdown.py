from __future__ import annotations

from app.utils.telegram_markdown import markdown_to_telegram_html, split_telegram_messages


def test_markdown_to_telegram_html_formats_agent_response():
    text = (
        "**Результат проверки**\n\n"
        "### Работает\n"
        "- **Bridge:** есть `data/cursor_bridge.env`\n"
        "- Модель: **composer-2.5**\n\n"
        "```python\nprint('<ok>')\n```\n"
        "Ссылка: [дока](https://example.com/a_b?x=1&y=2)"
    )

    result = markdown_to_telegram_html(text)

    assert "<b>Результат проверки</b>" in result
    assert "<b>Работает</b>" in result
    assert "• <b>Bridge:</b> есть <code>data/cursor_bridge.env</code>" in result
    assert "<pre>print(&#x27;&lt;ok&gt;&#x27;)</pre>" in result
    assert '<a href="https://example.com/a_b?x=1&amp;y=2">дока</a>' in result
    assert "**" not in result


def test_markdown_to_telegram_html_escapes_html_and_protects_identifiers():
    assert markdown_to_telegram_html("<script>&") == "&lt;script&gt;&amp;"
    assert markdown_to_telegram_html("*курсив* и CURSOR_API_KEY") == (
        "<i>курсив</i> и CURSOR_API_KEY"
    )


def test_split_telegram_messages_keeps_html_tags_balanced():
    text = "<b>" + ("слово " * 20) + "</b>"

    parts = split_telegram_messages(text, limit=30)

    assert len(parts) > 1
    assert all(len(part) <= 30 for part in parts)
    assert all(part.startswith("<b>") and part.endswith("</b>") for part in parts)
    assert "".join(part.removeprefix("<b>").removesuffix("</b>") for part in parts) == (
        "слово " * 20
    )
