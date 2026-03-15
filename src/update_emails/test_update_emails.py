"""Tests for update_emails.py — date derivation logic."""

from __future__ import annotations

import pytest

from update_emails import derive_after_date


class TestDeriveAfterDate:
    def test_iso_timestamp(self):
        metadata = {'downloaded_at': '2025-01-15T10:30:00+00:00'}
        result = derive_after_date(metadata)
        assert result == '2025-01-14'

    def test_date_only(self):
        metadata = {'downloaded_at': '2025-01-15'}
        result = derive_after_date(metadata)
        assert result == '2025-01-14'

    def test_falls_back_to_date_max(self):
        metadata = {'downloaded_at': '', 'date_max': '2025-03-10'}
        result = derive_after_date(metadata)
        assert result == '2025-03-09'

    def test_empty_metadata(self):
        assert derive_after_date({}) == ''

    def test_both_empty(self):
        assert derive_after_date({'downloaded_at': '', 'date_max': ''}) == ''

    def test_invalid_timestamp(self):
        assert derive_after_date({'downloaded_at': 'not-a-date'}) == ''

    def test_utc_z_suffix(self):
        metadata = {'downloaded_at': '2025-06-01T00:00:00Z'}
        result = derive_after_date(metadata)
        assert result == '2025-05-31'
