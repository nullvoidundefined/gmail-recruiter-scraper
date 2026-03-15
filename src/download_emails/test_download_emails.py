"""Tests for download_emails.py — query building and message conversion."""

from __future__ import annotations

import base64

import pytest

from download_emails import build_query, message_to_record


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode()


def _make_raw_message(
    *,
    msg_id: str = 'abc123',
    thread_id: str = 'thread456',
    from_header: str = 'Jane Doe <jane@example.com>',
    subject: str = 'Great opportunity',
    date: str = 'Wed, 15 Jan 2025 10:30:00 -0500',
    body_text: str = 'Hello, we have a role for you.',
) -> dict:
    """Build a dict resembling a raw Gmail API message response."""
    return {
        'id': msg_id,
        'threadId': thread_id,
        'payload': {
            'mimeType': 'text/plain',
            'headers': [
                {'name': 'From', 'value': from_header},
                {'name': 'Subject', 'value': subject},
                {'name': 'Date', 'value': date},
            ],
            'body': {'data': _b64(body_text)},
        },
    }


# ---------------------------------------------------------------------------
# build_query
# ---------------------------------------------------------------------------

class TestBuildQuery:
    def test_no_dates(self):
        q = build_query(after=None, before=None, config={})
        assert 'recruiter' in q.lower() or len(q) > 0

    def test_with_after(self):
        q = build_query(after='2025-01-01', before=None, config={})
        assert 'after:2025/01/01' in q

    def test_with_before(self):
        q = build_query(after=None, before='2025-06-30', config={})
        assert 'before:2025/06/30' in q

    def test_with_both_dates(self):
        q = build_query(after='2025-01-01', before='2025-06-30', config={})
        assert 'after:2025/01/01' in q
        assert 'before:2025/06/30' in q

    def test_custom_config_query(self):
        config = {'download': {'gmail_query': '"custom query"'}}
        q = build_query(after=None, before=None, config=config)
        assert '"custom query"' in q


# ---------------------------------------------------------------------------
# message_to_record
# ---------------------------------------------------------------------------

class TestMessageToRecord:
    def test_valid_message(self):
        record = message_to_record(_make_raw_message())
        assert record is not None
        assert record['id'] == 'abc123'
        assert record['thread_id'] == 'thread456'
        assert record['from_email'] == 'jane@example.com'
        assert record['from_name'] == 'Jane Doe'
        assert record['subject'] == 'Great opportunity'
        assert record['date'] == '2025-01-15'
        assert 'role for you' in record['body']

    def test_missing_from_returns_none(self):
        msg = _make_raw_message()
        msg['payload']['headers'] = [
            {'name': 'Subject', 'value': 'Test'},
            {'name': 'Date', 'value': 'Wed, 15 Jan 2025 10:30:00 -0500'},
        ]
        assert message_to_record(msg) is None

    def test_body_truncation(self):
        long_body = 'x' * 5000
        msg = _make_raw_message(body_text=long_body)
        record = message_to_record(msg, max_body_chars=100)
        assert record is not None
        assert len(record['body']) == 100

    def test_no_truncation_when_zero(self):
        long_body = 'x' * 5000
        msg = _make_raw_message(body_text=long_body)
        record = message_to_record(msg, max_body_chars=0)
        assert len(record['body']) == 5000

    def test_keys_are_alphabetically_sorted(self):
        record = message_to_record(_make_raw_message())
        keys = list(record.keys())
        assert keys == sorted(keys)
