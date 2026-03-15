"""Tests for validate_emails.py — cache integrity checks."""

from __future__ import annotations

import pytest

from validate_emails import validate


def _valid_data(emails=None, **meta_overrides):
    """Build a minimal valid emails.json structure."""
    if emails is None:
        emails = []
    metadata = {
        'schema_version': 1,
        'downloaded_at': '2025-01-15T00:00:00+00:00',
        'total_count': len(emails),
    }
    metadata.update(meta_overrides)
    return {'metadata': metadata, 'emails': emails}


def _email_entry(id='msg1', **overrides):
    entry = {
        'id': id,
        'thread_id': 'thread1',
        'from_email': 'a@b.com',
        'subject': 'Hi',
        'date': '2025-01-15',
        'body': 'Hello world',
    }
    entry.update(overrides)
    return entry


# ---------------------------------------------------------------------------
# Valid data
# ---------------------------------------------------------------------------

class TestValidateClean:
    def test_empty_emails_list(self):
        critical, warnings = validate(_valid_data(), verbose=False)
        assert critical == []

    def test_one_valid_email(self):
        data = _valid_data(emails=[_email_entry()])
        critical, warnings = validate(data, verbose=False)
        assert critical == []


# ---------------------------------------------------------------------------
# Metadata issues
# ---------------------------------------------------------------------------

class TestValidateMetadata:
    def test_missing_metadata(self):
        critical, _ = validate({'emails': []}, verbose=False)
        assert any('metadata' in c.lower() for c in critical)

    def test_missing_metadata_fields(self):
        data = {'metadata': {'extra': True}, 'emails': []}
        critical, _ = validate(data, verbose=False)
        assert any('schema_version' in c for c in critical)
        assert any('downloaded_at' in c for c in critical)
        assert any('total_count' in c for c in critical)

    def test_count_mismatch_warning(self):
        data = _valid_data(emails=[_email_entry()], total_count=99)
        _, warnings = validate(data, verbose=False)
        assert any('99' in w and '1' in w for w in warnings)


# ---------------------------------------------------------------------------
# Email-level issues
# ---------------------------------------------------------------------------

class TestValidateEmails:
    def test_missing_emails_key(self):
        critical, _ = validate({'metadata': {'schema_version': 1}}, verbose=False)
        assert any("'emails'" in c for c in critical)

    def test_emails_not_a_list(self):
        data = _valid_data()
        data['emails'] = 'not a list'
        critical, _ = validate(data, verbose=False)
        assert any('not a list' in c for c in critical)

    def test_duplicate_ids(self):
        data = _valid_data(emails=[_email_entry(id='dup'), _email_entry(id='dup')])
        critical, _ = validate(data, verbose=False)
        assert any('Duplicate' in c for c in critical)

    def test_missing_required_field(self):
        entry = _email_entry()
        del entry['subject']
        data = _valid_data(emails=[entry])
        critical, _ = validate(data, verbose=False)
        assert any('subject' in c for c in critical)

    def test_bad_date_format(self):
        data = _valid_data(emails=[_email_entry(date='Jan 15 2025')])
        critical, _ = validate(data, verbose=False)
        assert any('YYYY-MM-DD' in c for c in critical)

    def test_empty_date_is_warning(self):
        data = _valid_data(emails=[_email_entry(date='')])
        critical, warnings = validate(data, verbose=False)
        assert any('empty date' in w for w in warnings)

    def test_empty_body_is_warning(self):
        data = _valid_data(emails=[_email_entry(body='')])
        _, warnings = validate(data, verbose=False)
        assert any('empty bodies' in w for w in warnings)

    def test_no_id_is_critical(self):
        entry = _email_entry()
        entry['id'] = ''
        data = _valid_data(emails=[entry])
        critical, _ = validate(data, verbose=False)
        assert any("no 'id'" in c for c in critical)
