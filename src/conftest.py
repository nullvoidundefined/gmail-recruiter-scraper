"""Shared fixtures for the test suite."""

from __future__ import annotations

import pytest

import email_utils
from parse_recruiters import Scorer, ScoringConfig


@pytest.fixture(autouse=True)
def _reset_config_cache():
    """Ensure each test starts with a clean config cache."""
    email_utils.reset_config_cache()
    yield
    email_utils.reset_config_cache()


@pytest.fixture
def scoring_config() -> ScoringConfig:
    """A minimal ScoringConfig with enough data for unit tests."""
    return ScoringConfig(
        blocked_domains=['spamcorp.com'],
        blocked_sender_patterns=[r'noreply@'],
        blocked_subject_patterns=[r'(?i)unsubscribe'],
        allowed_sender_patterns=[r'noreply@trusted\.com'],
        strong_positive=[(5, r'\brecruiter\b')],
        moderate_positive=[(3, r'\bhiring\b')],
        negative=[(-4, r'\bunsubscribe\b')],
        remote_patterns=[r'\bremote\b', r'\bwork from home\b'],
        onsite_patterns=[r'\bonsite\b', r'\bhybrid\b'],
        known_recruiter_domains=['recruitco.com'],
        min_score=2,
        medium_threshold=6,
        high_threshold=12,
    )


@pytest.fixture
def scorer(scoring_config) -> Scorer:
    return Scorer(scoring_config)


def make_email(
    *,
    id: str = 'msg001',
    thread_id: str = 'thread001',
    from_email: str = 'jane.doe@example.com',
    from_name: str = 'Jane Doe',
    subject: str = 'Senior Engineer opportunity',
    date: str = '2025-01-15',
    body: str = 'We are hiring a recruiter for a remote position.',
) -> dict:
    """Helper to build a sample email dict matching the emails.json schema."""
    return {
        'body': body,
        'date': date,
        'from_email': from_email,
        'from_name': from_name,
        'id': id,
        'subject': subject,
        'thread_id': thread_id,
    }
