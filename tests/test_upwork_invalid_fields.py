from app.services.upwork_browser import (
    _proposal_form_rejected,
    _proposal_validation_message,
    format_upwork_invalid_field_lines,
    normalize_upwork_invalid_fields,
)
from app.telegram.bot import format_upwork_failure_message


def test_rate_increase_placeholder_line() -> None:
    lines = format_upwork_invalid_field_lines(
        [
            {
                "label": "Schedule a rate increase",
                "id": "rate-frequency",
                "error": "",
                "value": "Select a frequency",
                "kind": "combobox",
            }
        ]
    )
    assert lines == ["Schedule a rate increase: всё ещё Select a frequency"]


def test_normalize_drops_cover_letter_and_keeps_rate_value() -> None:
    fields = normalize_upwork_invalid_fields(
        [
            {
                "label": "Cover letter",
                "id": "coverLetter",
                "kind": "textarea",
                "value": "Long proposal text that must not leak",
                "error": "Required",
            },
            {
                "label": "Hourly rate",
                "id": "step-rate",
                "kind": "rate",
                "value": "1515",
                "error": "Enter a valid amount",
            },
            {
                "label": "Notes",
                "id": "notes",
                "kind": "control",
                "value": "free text that is not a rate",
                "error": "Required",
            },
        ]
    )
    assert [item["id"] for item in fields] == ["step-rate", "notes"]
    assert fields[0]["value"] == "1515"
    assert fields[1]["value"] == ""
    assert "Long proposal" not in str(fields)


def test_banner_alone_is_known_validation_failure() -> None:
    assert _proposal_form_rejected("Please fix the errors below", [], [])
    assert not _proposal_form_rejected("proposal form", [], [])
    message = _proposal_validation_message(
        ["Please fix the errors below"],
        [
            {
                "label": "Schedule a rate increase",
                "id": "rate-frequency",
                "value": "Select a frequency",
                "error": "This field is required",
                "kind": "combobox",
            }
        ],
    )
    assert message.startswith("Upwork отклонил форму отклика:")
    assert "Schedule a rate increase: всё ещё Select a frequency" in message
    assert "ambiguous" not in message


def test_upwork_failure_lists_invalid_fields() -> None:
    text = format_upwork_failure_message(
        None,
        "Upwork отклонил форму отклика",
        {
            "platform": "upwork",
            "job_url": "https://www.upwork.com/jobs/Foo_~022133/",
            "validation_errors": ["Please fix the errors below"],
            "invalid_fields": [
                {
                    "label": "Schedule a rate increase",
                    "id": "rate-frequency",
                    "value": "Select a frequency",
                    "error": "",
                    "kind": "combobox",
                }
            ],
        },
    )
    assert "Поля формы" in text
    assert "Schedule a rate increase: всё ещё Select a frequency" in text
    assert "Please fix the errors below" in text
    assert "Long proposal" not in text
