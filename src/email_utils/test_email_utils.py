"""Tests for email_utils.py — parsing, extraction, atomic writes, config."""

from __future__ import annotations

import base64
import json
import os
import tempfile

import pytest

import email_utils


# ---------------------------------------------------------------------------
# parse_from_header
# ---------------------------------------------------------------------------

class TestParseFromHeader:
    def test_plain_email(self):
        email, name = email_utils.parse_from_header('user@example.com')
        assert email == 'user@example.com'
        assert name is None

    def test_name_and_email(self):
        email, name = email_utils.parse_from_header('Jane Doe <jane@example.com>')
        assert email == 'jane@example.com'
        assert name == 'Jane Doe'

    def test_quoted_name(self):
        email, name = email_utils.parse_from_header('"Jane Doe" <jane@example.com>')
        assert email == 'jane@example.com'
        assert name == 'Jane Doe'

    def test_empty_string(self):
        assert email_utils.parse_from_header('') == (None, None)

    def test_no_recognizable_email(self):
        assert email_utils.parse_from_header('not-an-email') == (None, None)

    def test_angle_brackets_no_name(self):
        email, name = email_utils.parse_from_header('<user@example.com>')
        assert email == 'user@example.com'
        assert name is None


# ---------------------------------------------------------------------------
# get_plain_text_body
# ---------------------------------------------------------------------------

def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode()


class TestGetPlainTextBody:
    def test_simple_body(self):
        msg = {'payload': {'mimeType': 'text/plain', 'body': {'data': _b64('Hello')}}}
        assert email_utils.get_plain_text_body(msg) == 'Hello'

    def test_multipart_prefers_plain(self):
        msg = {
            'payload': {
                'mimeType': 'multipart/alternative',
                'parts': [
                    {'mimeType': 'text/plain', 'body': {'data': _b64('Plain text')}},
                    {'mimeType': 'text/html', 'body': {'data': _b64('<b>HTML</b>')}},
                ],
            }
        }
        assert email_utils.get_plain_text_body(msg) == 'Plain text'

    def test_empty_payload(self):
        assert email_utils.get_plain_text_body({}) == ''
        assert email_utils.get_plain_text_body({'payload': {}}) == ''

    def test_html_fallback(self):
        msg = {'payload': {'mimeType': 'text/html', 'body': {'data': _b64('<p>Hi</p>')}}}
        assert email_utils.get_plain_text_body(msg) == '<p>Hi</p>'

    def test_nested_multipart(self):
        msg = {
            'payload': {
                'mimeType': 'multipart/mixed',
                'parts': [
                    {
                        'mimeType': 'multipart/alternative',
                        'parts': [
                            {'mimeType': 'text/plain', 'body': {'data': _b64('Nested plain')}},
                        ],
                    },
                ],
            }
        }
        assert email_utils.get_plain_text_body(msg) == 'Nested plain'


# ---------------------------------------------------------------------------
# Contact detail extractors
# ---------------------------------------------------------------------------

class TestExtractPhone:
    @pytest.mark.parametrize('body, expected', [
        ('Call me at (555) 123-4567', '(555) 123-4567'),
        ('Phone: 555.123.4567', '555.123.4567'),
        ('Reach me at +1 (555) 123-4567', '+1 (555) 123-4567'),
        ('No phone here', None),
    ])
    def test_patterns(self, body, expected):
        assert email_utils.extract_phone(body) == expected


class TestExtractLinkedin:
    def test_found(self):
        body = 'Connect with me: https://www.linkedin.com/in/jane-doe'
        assert email_utils.extract_linkedin(body) == 'https://www.linkedin.com/in/jane-doe'

    def test_without_www(self):
        body = 'Profile: https://linkedin.com/in/john-smith'
        assert email_utils.extract_linkedin(body) == 'https://linkedin.com/in/john-smith'

    def test_not_found(self):
        assert email_utils.extract_linkedin('No links here') is None


class TestExtractCompany:
    def test_from_body_at_pattern(self):
        result = email_utils.extract_company('r@x.com', 'I work at Acme Corp.')
        assert result == 'Acme Corp'

    def test_from_body_hiring_pattern(self):
        result = email_utils.extract_company('r@x.com', 'TechStart is hiring engineers')
        assert result == 'TechStart'

    def test_from_domain(self):
        result = email_utils.extract_company('recruiter@bigcorp.com', '')
        assert result == 'Bigcorp'

    def test_domain_with_subdomain(self):
        result = email_utils.extract_company('hr@mail.acme-tech.io', '')
        assert result == 'Acme Tech'

    def test_no_at_sign(self):
        assert email_utils.extract_company('noemail', '') is None


# ---------------------------------------------------------------------------
# Date utilities
# ---------------------------------------------------------------------------

class TestParseDateToIso:
    def test_rfc2822(self):
        assert email_utils.parse_date_to_iso('Mon, 15 Jan 2025 09:00:00 -0500') == '2025-01-15'

    def test_empty(self):
        assert email_utils.parse_date_to_iso('') is None

    def test_invalid(self):
        assert email_utils.parse_date_to_iso('not-a-date') is None


class TestParseIsoDate:
    def test_valid(self):
        dt = email_utils.parse_iso_date('2025-01-15')
        assert dt is not None
        assert dt.year == 2025
        assert dt.month == 1
        assert dt.day == 15

    def test_empty(self):
        assert email_utils.parse_iso_date('') is None

    def test_invalid(self):
        assert email_utils.parse_iso_date('Jan 15, 2025') is None


# ---------------------------------------------------------------------------
# Atomic file writes
# ---------------------------------------------------------------------------

class TestAtomicWriteJson:
    def test_writes_valid_json(self, tmp_path):
        path = str(tmp_path / 'test.json')
        data = {'key': 'value', 'numbers': [1, 2, 3]}
        email_utils.atomic_write_json(path, data)

        with open(path) as f:
            loaded = json.load(f)
        assert loaded == data

    def test_creates_parent_directories(self, tmp_path):
        path = str(tmp_path / 'nested' / 'dir' / 'test.json')
        email_utils.atomic_write_json(path, [1, 2])

        with open(path) as f:
            assert json.load(f) == [1, 2]

    def test_overwrites_existing(self, tmp_path):
        path = str(tmp_path / 'test.json')
        email_utils.atomic_write_json(path, {'v': 1})
        email_utils.atomic_write_json(path, {'v': 2})

        with open(path) as f:
            assert json.load(f)['v'] == 2


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------

class TestLoadConfig:
    def test_missing_file_returns_empty_dict(self, tmp_path):
        result = email_utils.load_config(str(tmp_path / 'nonexistent.toml'))
        assert result == {}

    def test_caching(self, tmp_path):
        email_utils.load_config(str(tmp_path / 'nonexistent.toml'))
        second = email_utils.load_config('any-other-path.toml')
        assert second == {}

    def test_reset_cache(self, tmp_path):
        email_utils.load_config(str(tmp_path / 'a.toml'))
        email_utils.reset_config_cache()
        result = email_utils.load_config(str(tmp_path / 'b.toml'))
        assert result == {}
