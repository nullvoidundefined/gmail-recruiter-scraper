"""Tests for parse_recruiters.py — scoring, filtering, dedup, processing."""

from __future__ import annotations

import pytest

from conftest import make_email
from parse_recruiters import (
    Scorer,
    ScoringConfig,
    collapse_threads,
    dedup_by_email,
    process_emails,
    scoring_config_from_toml,
)


# ---------------------------------------------------------------------------
# ScoringConfig + TOML loading
# ---------------------------------------------------------------------------

class TestScoringConfig:
    def test_defaults(self):
        cfg = ScoringConfig()
        assert cfg.min_score == 2
        assert cfg.medium_threshold == 6
        assert cfg.high_threshold == 12
        assert cfg.strong_positive == []

    def test_from_toml_empty(self):
        cfg = scoring_config_from_toml({})
        assert cfg.min_score == 2
        assert cfg.blocked_domains == []

    def test_from_toml_partial(self):
        toml = {
            'scoring': {'min_score': 5, 'high_threshold': 20},
            'exclusions': {'blocked_domains': ['spam.com']},
        }
        cfg = scoring_config_from_toml(toml)
        assert cfg.min_score == 5
        assert cfg.high_threshold == 20
        assert cfg.medium_threshold == 6
        assert cfg.blocked_domains == ['spam.com']


# ---------------------------------------------------------------------------
# Scorer — sender/subject filtering
# ---------------------------------------------------------------------------

class TestScorerFiltering:
    def test_blocked_domain(self, scorer):
        assert scorer.is_blocked_sender('anyone@spamcorp.com') is True

    def test_blocked_subdomain(self, scorer):
        assert scorer.is_blocked_sender('user@mail.spamcorp.com') is True

    def test_blocked_pattern(self, scorer):
        assert scorer.is_blocked_sender('noreply@whatever.com') is True

    def test_allowed_override(self, scorer):
        assert scorer.is_blocked_sender('noreply@trusted.com') is False

    def test_clean_sender(self, scorer):
        assert scorer.is_blocked_sender('jane@goodcompany.com') is False

    def test_blocked_subject(self, scorer):
        assert scorer.is_blocked_subject('Click to unsubscribe') is True

    def test_clean_subject(self, scorer):
        assert scorer.is_blocked_subject('Software Engineer role') is False


# ---------------------------------------------------------------------------
# Scorer — scoring and classification
# ---------------------------------------------------------------------------

class TestScorerScoring:
    def test_keyword_scoring(self, scorer):
        score, reasons, _ = scorer.score_and_classify(
            'We need a recruiter', 'We are hiring engineers', 'bot@example.com'
        )
        assert score >= 8  # recruiter(5) + hiring(3)
        assert any('recruiter' in r for r in reasons)
        assert any('hiring' in r for r in reasons)

    def test_personal_sender_bonus(self, scorer):
        score, reasons, _ = scorer.score_and_classify('Hi', '', 'jane.doe@example.com')
        assert any('personal sender' in r for r in reasons)

    def test_noreply_no_personal_bonus(self, scorer):
        score, reasons, _ = scorer.score_and_classify('Hi', '', 'noreply@example.com')
        assert not any('personal sender' in r for r in reasons)

    def test_inmail_bonus(self, scorer):
        score, reasons, _ = scorer.score_and_classify('Hi', '', 'inmail-hit@linkedin.com')
        assert any('InMail' in r for r in reasons)

    def test_known_recruiter_domain(self, scorer):
        score, reasons, _ = scorer.score_and_classify('Hi', '', 'alice@recruitco.com')
        assert any('known recruiter domain' in r for r in reasons)

    def test_negative_keywords(self, scorer):
        score, reasons, _ = scorer.score_and_classify(
            'Please unsubscribe', '', 'bot@example.com'
        )
        assert any(r.startswith('-') for r in reasons)


class TestScorerTrackDetection:
    def test_remote_only(self, scorer):
        _, _, track = scorer.score_and_classify('Remote role', '', 'a@b.com')
        assert track == 'Remote-Only'

    def test_onsite_hybrid(self, scorer):
        _, _, track = scorer.score_and_classify('Hybrid role', '', 'a@b.com')
        assert track == 'Onsite/Hybrid'

    def test_onsite_overrides_remote(self, scorer):
        _, _, track = scorer.score_and_classify('Remote or hybrid', '', 'a@b.com')
        assert track == 'Onsite/Hybrid'

    def test_unknown(self, scorer):
        _, _, track = scorer.score_and_classify('Software role', '', 'a@b.com')
        assert track == 'Unknown'


class TestConfidenceTier:
    def test_high(self, scorer):
        assert scorer.confidence_tier(15) == 'high'
        assert scorer.confidence_tier(12) == 'high'

    def test_medium(self, scorer):
        assert scorer.confidence_tier(6) == 'medium'
        assert scorer.confidence_tier(11) == 'medium'

    def test_low(self, scorer):
        assert scorer.confidence_tier(5) == 'low'
        assert scorer.confidence_tier(0) == 'low'


# ---------------------------------------------------------------------------
# Thread collapsing and deduplication
# ---------------------------------------------------------------------------

class TestCollapseThreads:
    def test_keeps_latest_per_thread(self):
        records = [
            {'thread_id': 't1', 'email_id': 'a', 'last_contact': '2025-01-01', 'email': 'x@y.com'},
            {'thread_id': 't1', 'email_id': 'b', 'last_contact': '2025-01-10', 'email': 'x@y.com'},
        ]
        result = collapse_threads(records)
        assert len(result) == 1
        assert result[0]['email_id'] == 'b'

    def test_no_thread_id_treated_individually(self):
        records = [
            {'thread_id': '', 'email_id': 'a', 'last_contact': '2025-01-01', 'email': 'x@y.com'},
            {'thread_id': '', 'email_id': 'b', 'last_contact': '2025-01-10', 'email': 'z@y.com'},
        ]
        result = collapse_threads(records)
        assert len(result) == 2

    def test_different_threads_kept(self):
        records = [
            {'thread_id': 't1', 'email_id': 'a', 'last_contact': '2025-01-01', 'email': 'x@y.com'},
            {'thread_id': 't2', 'email_id': 'b', 'last_contact': '2025-01-01', 'email': 'z@y.com'},
        ]
        result = collapse_threads(records)
        assert len(result) == 2


class TestDedupByEmail:
    def test_keeps_latest_per_email(self):
        records = [
            {'email': 'jane@co.com', 'last_contact': '2025-01-01', 'score': 5},
            {'email': 'Jane@CO.com', 'last_contact': '2025-01-15', 'score': 8},
        ]
        result = dedup_by_email(records)
        assert len(result) == 1
        assert result[0]['last_contact'] == '2025-01-15'

    def test_different_emails_kept(self):
        records = [
            {'email': 'a@co.com', 'last_contact': '2025-01-01'},
            {'email': 'b@co.com', 'last_contact': '2025-01-01'},
        ]
        assert len(dedup_by_email(records)) == 2


# ---------------------------------------------------------------------------
# process_emails integration
# ---------------------------------------------------------------------------

class TestProcessEmails:
    def test_accepted_email(self, scorer):
        emails = [make_email(body='We are hiring a recruiter for a remote role.')]
        candidates, stats = process_emails(emails, scorer, None, None, False)
        assert stats['accepted'] == 1
        assert len(candidates) == 1
        assert candidates[0]['email'] == 'jane.doe@example.com'

    def test_date_filter_after(self, scorer):
        emails = [make_email(date='2024-06-01')]
        _, stats = process_emails(emails, scorer, '2025-01-01', None, False)
        assert stats['date_filtered'] == 1
        assert stats['accepted'] == 0

    def test_date_filter_before(self, scorer):
        emails = [make_email(date='2025-06-01')]
        _, stats = process_emails(emails, scorer, None, '2025-01-01', False)
        assert stats['date_filtered'] == 1

    def test_blocked_sender(self, scorer):
        emails = [make_email(from_email='noreply@spamcorp.com')]
        _, stats = process_emails(emails, scorer, None, None, False)
        assert stats['sender_blocked'] == 1

    def test_low_score_filtered(self, scorer):
        emails = [make_email(
            body='Nothing relevant here at all.',
            subject='Hello',
            from_email='bot@example.com',
            from_name='Bot',
        )]
        _, stats = process_emails(emails, scorer, None, None, False)
        assert stats['low_score'] == 1

    def test_candidate_fields(self, scorer):
        emails = [make_email(
            body='We are hiring a recruiter, call 555-123-4567 '
                 'https://linkedin.com/in/jdoe',
        )]
        candidates, _ = process_emails(emails, scorer, None, None, False)
        record = candidates[0]
        assert record['name'] == 'Jane Doe'
        assert record['status'] == 'To Contact'
        assert record['phone'] == '555-123-4567'
        assert 'linkedin.com/in/jdoe' in record['linkedin']
        assert record['track'] in ('Remote-Only', 'Onsite/Hybrid', 'Unknown')
