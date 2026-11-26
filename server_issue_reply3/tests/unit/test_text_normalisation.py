"""Typographic damage from rich-text email.

A real ticket lost its entire request body to one non-breaking space: the reply
would have told the partner that fields they had plainly sent were missing.
"""

from __future__ import annotations

from app.evidence.curl_parser import find_curl_blocks, parse_curl
from app.evidence.text import normalise

NBSP = " "


def test_non_breaking_spaces_become_ordinary_spaces():
    assert normalise(f"a{NBSP}b") == "a b"


def test_zero_width_characters_are_removed():
    assert normalise("de\u200bveloper﻿_key") == "developer_key"


def test_smart_quotes_become_straight_quotes():
    assert normalise("“user_code”: ‘123’") == '"user_code": \'123\''


def test_credentials_and_urls_are_untouched():
    value = "becbbce45f79c6f5109f848acd540567 https://staging.eko.in:25004/ekoapi/v3/x"
    assert normalise(value) == value
    assert normalise("12ePTZolsOAaZbXd7qaA+7hUIJT+TjbUXbVwOREAJV8=").endswith("=")


def test_empty_input_is_safe():
    assert normalise("") == ""


def test_a_curl_body_indented_with_nbsp_still_parses():
    """Exactly the shape that arrived from a live ticket."""
    command = (
        "curl --location 'https://staging.eko.in/ekoapi/v3/tools/kyc/vehicle-rc' \\\n"
        "--header 'content-type: application/json' \\\n"
        "--data '{\n"
        f'{NBSP} "initiator_id": "8000088766",\n'
        f'{NBSP} "vehicle_number": "HR26DA8398"\n'
        "}'"
    )
    parsed = parse_curl(normalise(command))
    assert parsed.body["initiator_id"] == "8000088766"
    assert parsed.body["vehicle_number"] == "HR26DA8398"


def test_a_double_spaced_curl_is_not_truncated():
    """HTML-to-text conversion puts a blank line after every div."""
    command = (
        "curl --location ' https://staging.eko.in/ekoapi/v3/tools/kyc/vehicle-rc ' \\\n\n"
        "--header 'developer_key: abc' \\\n\n"
        "--header 'content-type: application/json' \\\n\n"
        "--data '{\n\n"
        '  "vehicle_number": "HR26DA8398"\n\n'
        "}'\n\nResponse:\n\n403\n"
    )
    block = find_curl_blocks(command)[0]
    parsed = parse_curl(block)
    assert parsed.url == "https://staging.eko.in/ekoapi/v3/tools/kyc/vehicle-rc"
    assert parsed.headers["developer_key"] == "abc"
    assert parsed.body["vehicle_number"] == "HR26DA8398"
    assert "403" not in block  # the command ended where it should
