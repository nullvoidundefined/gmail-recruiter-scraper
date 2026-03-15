#!/usr/bin/env python3
"""
parse_recruiters.py — Extract recruiter contacts from the emails.json cache.

Usage:
    PYTHONPATH=src python -m parse_recruiters [options]

Options:
    --input PATH           Path to emails.json (default: out/emails.json)
    --output-dir DIR       Directory for output files (default: "out")
    --filter-after DATE    Only consider emails on/after YYYY-MM-DD
    --filter-before DATE   Only consider emails on/before YYYY-MM-DD
    --config PATH          Path to config.toml (default: config.toml)
    --dry-run              Print results to stdout, do not write files
    --verbose              Show per-email scoring details
    --quiet                Only print the final summary line

Output:
    <output-dir>/recruiters.json
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Optional

import email_utils

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Scoring config
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class ScoringConfig:
    allowed_sender_patterns: list = field(default_factory=list)
    blocked_domains: list = field(default_factory=list)
    blocked_sender_patterns: list = field(default_factory=list)
    blocked_subject_patterns: list = field(default_factory=list)
    high_threshold: int = 12
    known_recruiter_domains: list = field(default_factory=list)
    medium_threshold: int = 6
    min_score: int = 2
    moderate_positive: list = field(default_factory=list)
    negative: list = field(default_factory=list)
    onsite_patterns: list = field(default_factory=list)
    remote_patterns: list = field(default_factory=list)
    strong_positive: list = field(default_factory=list)


def scoring_config_from_toml(config: dict) -> ScoringConfig:
    scoring_config = ScoringConfig()
    scoring = config.get('scoring', {})
    scoring_config.high_threshold = scoring.get('high_threshold', 12)
    scoring_config.medium_threshold = scoring.get('medium_threshold', 6)
    scoring_config.min_score = scoring.get('min_score', 2)

    keywords = config.get('keywords', {})
    scoring_config.moderate_positive = keywords.get('moderate_positive', [])
    scoring_config.negative = keywords.get('negative', [])
    scoring_config.onsite_patterns = keywords.get('onsite', {}).get('patterns', [])
    scoring_config.remote_patterns = keywords.get('remote', {}).get('patterns', [])
    scoring_config.strong_positive = keywords.get('strong_positive', [])

    exclusions = config.get('exclusions', {})
    scoring_config.allowed_sender_patterns = exclusions.get('allowed_sender_patterns', [])
    scoring_config.blocked_domains = exclusions.get('blocked_domains', [])
    scoring_config.blocked_sender_patterns = exclusions.get('blocked_sender_patterns', [])
    scoring_config.blocked_subject_patterns = exclusions.get('blocked_subject_patterns', [])
    scoring_config.known_recruiter_domains = config.get('domains', {}).get('known_recruiter_domains', [])
    
    return scoring_config


# ─────────────────────────────────────────────────────────────────────────────
# Scorer — pre-compiles all regex patterns once at init time
# ─────────────────────────────────────────────────────────────────────────────

def _compile_scored(pairs: list) -> list[tuple[int, re.Pattern]]:
    return [(points, re.compile(pattern, re.I)) for points, pattern in pairs]


def _compile_plain(patterns: list) -> list[re.Pattern]:
    return [re.compile(pattern, re.I) for pattern in patterns]


class Scorer:
    def __init__(self, scoring_config: ScoringConfig):
        self.scoring_config = scoring_config
        self._blocked_domains = set(
            domain.lower() for domain in scoring_config.blocked_domains
        )

        self._keyword_patterns = (
            _compile_scored(scoring_config.strong_positive)
            + _compile_scored(scoring_config.moderate_positive)
            + _compile_scored(scoring_config.negative)
        )
        self._remote_re = _compile_plain(scoring_config.remote_patterns)
        self._onsite_re = _compile_plain(scoring_config.onsite_patterns)
        self._blocked_sender_re = _compile_plain(scoring_config.blocked_sender_patterns)
        self._allowed_sender_re = _compile_plain(scoring_config.allowed_sender_patterns)
        self._blocked_subject_re = _compile_plain(scoring_config.blocked_subject_patterns)

    # ── Sender filtering ──────────────────────────────────────────────────

    def is_blocked_sender(self, email_addr: str) -> bool:
        lower = email_addr.lower()
        domain = lower.split('@')[-1] if '@' in lower else lower

        if domain in self._blocked_domains:
            return True
        if any(domain.endswith('.' + blocked_domain) for blocked_domain in self._blocked_domains):
            return True

        for blocked_pattern in self._blocked_sender_re:
            if blocked_pattern.search(lower):
                if any(allowed_pattern.search(lower) for allowed_pattern in self._allowed_sender_re):
                    return False
                return True

        return False

    def is_blocked_subject(self, subject: str) -> bool:
        return any(subject_pattern.search(subject) for subject_pattern in self._blocked_subject_re)

    # ── Combined scoring + track detection (single text scan) ─────────────

    def score_and_classify(
        self, subject: str, body: str, from_email: str,
    ) -> tuple[int, list[str], str]:
        """Return (score, reasons, track) in a single pass over the text."""
        text = subject + '\n' + body
        total_score = 0
        reasons: list[str] = []

        for points, keyword_pattern in self._keyword_patterns:
            keyword_match = keyword_pattern.search(text)
            if keyword_match:
                total_score += points
                prefix = f"+{points}" if points > 0 else str(points)
                reasons.append(f"{prefix}: {keyword_match.group(0).strip()[:60]}")

        local_part = from_email.split('@')[0].lower() if '@' in from_email else from_email.lower()
        if '.' in local_part and 'noreply' not in local_part and 'notify' not in local_part:
            total_score += 2
            reasons.append("+2: personal sender address")

        if 'inmail' in from_email.lower():
            total_score += 4
            reasons.append("+4: LinkedIn InMail")

        domain = from_email.split('@')[-1].lower() if '@' in from_email else ''
        for known_domain in self.scoring_config.known_recruiter_domains:
            if known_domain.lower() in domain:
                total_score += 3
                reasons.append(f"+3: known recruiter domain ({known_domain})")
                break

        has_remote = any(pattern.search(text) for pattern in self._remote_re)
        has_onsite = any(pattern.search(text) for pattern in self._onsite_re)
        if has_remote and not has_onsite:
            track = 'Remote-Only'
        elif has_onsite:
            track = 'Onsite/Hybrid'
        else:
            track = 'Unknown'

        return total_score, reasons, track

    def confidence_tier(self, score: int) -> str:
        if score >= self.scoring_config.high_threshold:
            return 'high'
        if score >= self.scoring_config.medium_threshold:
            return 'medium'
        return 'low'


# ─────────────────────────────────────────────────────────────────────────────
# Thread collapsing and deduplication
# ─────────────────────────────────────────────────────────────────────────────

def collapse_threads(candidate_records: list[dict]) -> list[dict]:
    """Group by thread_id, keep the record with the latest date per thread.

    If thread_id is empty (or identical across all), falls back to the
    email-address dedup in the next step.
    """
    threads: dict[str, dict] = {}

    for record in candidate_records:
        thread_id = record.get('thread_id') or ''
        if not thread_id:
            thread_id = f"__no_thread_{record['email_id']}"

        existing = threads.get(thread_id)
        if existing is None:
            threads[thread_id] = record
        else:
            if (record.get('last_contact') or '') > (existing.get('last_contact') or ''):
                threads[thread_id] = record

    return list(threads.values())


def dedup_by_email(records: list[dict]) -> list[dict]:
    """One entry per recruiter email address, keeping the latest contact date."""
    by_email: dict[str, dict] = {}

    for record in records:
        email = record['email'].lower()
        existing = by_email.get(email)
        if existing is None:
            by_email[email] = record
        else:
            if (record.get('last_contact') or '') > (existing.get('last_contact') or ''):
                by_email[email] = record

    return list(by_email.values())


# ─────────────────────────────────────────────────────────────────────────────
# Main processing
# ─────────────────────────────────────────────────────────────────────────────

def process_emails(
    emails: list[dict],
    scorer: Scorer,
    filter_after: Optional[str],
    filter_before: Optional[str],
    verbose: bool,
) -> tuple[list[dict], dict]:
    """Filter emails and extract recruiter records."""
    candidates: list[dict] = []
    stats = {
        'total': len(emails),
        'date_filtered': 0,
        'sender_blocked': 0,
        'subject_blocked': 0,
        'low_score': 0,
        'accepted': 0,
    }

    for email in emails:
        body = email.get('body', '')
        date = email.get('date', '')
        email_id = email.get('id', '')
        from_email = email.get('from_email', '')
        from_name = email.get('from_name', '')
        subject = email.get('subject', '')
        thread_id = email.get('thread_id', '')

        if filter_after and date and date < filter_after:
            stats['date_filtered'] += 1
            continue
        if filter_before and date and date > filter_before:
            stats['date_filtered'] += 1
            continue

        if scorer.is_blocked_sender(from_email):
            stats['sender_blocked'] += 1
            if verbose:
                logger.debug("BLOCKED sender: %s — %s", from_email, subject[:60])
            continue

        if scorer.is_blocked_subject(subject):
            stats['subject_blocked'] += 1
            if verbose:
                logger.debug("BLOCKED subject: %s — %s", from_email, subject[:60])
            continue

        score, reasons, track = scorer.score_and_classify(subject, body, from_email)
        if score < scorer.scoring_config.min_score:
            stats['low_score'] += 1
            if verbose:
                logger.debug("LOW SCORE (%d): %s — %s", score, from_email, subject[:60])
            continue

        stats['accepted'] += 1

        company = email_utils.extract_company(from_email, body)
        confidence = scorer.confidence_tier(score)
        linkedin = email_utils.extract_linkedin(body)
        phone = email_utils.extract_phone(body)

        recruiter_name = from_name or from_email.split('@')[0].replace('.', ' ').title()

        body_words = body.split()
        body_preview = ' '.join(body_words[:50]) + ('\u2026' if len(body_words) > 50 else '')

        candidates.append({
            'body_preview': body_preview,
            'company': company or '',
            'confidence': confidence,
            'email': from_email,
            'email_id': email_id,
            'last_contact': date,
            'linkedin': linkedin or '',
            'matched_keywords': reasons[:10],
            'name': recruiter_name,
            'phone': phone or '',
            'score': score,
            'status': 'To Contact',
            'subject': subject,
            'thread_id': thread_id,
            'track': track,
        })

    logger.info(
        "Filter stats: total=%d  date_filtered=%d  sender_blocked=%d  "
        "subject_blocked=%d  low_score=%d  accepted=%d",
        stats['total'], stats['date_filtered'], stats['sender_blocked'],
        stats['subject_blocked'], stats['low_score'], stats['accepted'],
    )

    return candidates, stats


# ─────────────────────────────────────────────────────────────────────────────
# Output
# ─────────────────────────────────────────────────────────────────────────────

def print_summary(records: list[dict], stats: dict) -> None:
    high_confidence = sum(1 for record in records if record['confidence'] == 'high')
    low_confidence = sum(1 for record in records if record['confidence'] == 'low')
    medium_confidence = sum(1 for record in records if record['confidence'] == 'medium')
    onsite_count = sum(1 for record in records if record['track'] == 'Onsite/Hybrid')
    remote_count = sum(1 for record in records if record['track'] == 'Remote-Only')
    total = len(records)
    unknown_track = total - remote_count - onsite_count
    with_linkedin = sum(1 for record in records if record.get('linkedin'))
    with_phone = sum(1 for record in records if record.get('phone'))

    print(f"\n{'\u2500'*56}")
    print(f"  Recruiter parse summary")
    print(f"{'\u2500'*56}")
    print(f"  Emails processed:  {stats['total']}")
    print(f"    Date filtered:   {stats['date_filtered']}")
    print(f"    Sender blocked:  {stats['sender_blocked']}")
    print(f"    Subject blocked: {stats['subject_blocked']}")
    print(f"    Low score:       {stats['low_score']}")
    print(f"    Accepted:        {stats['accepted']}")
    print(f"{'\u2500'*56}")
    print(f"  Unique recruiters: {total}")
    print(f"  Track:  Remote-Only={remote_count}  Onsite/Hybrid={onsite_count}  Unknown={unknown_track}")
    print(f"  Confidence:  high={high_confidence}  medium={medium_confidence}  low={low_confidence}")
    print(f"  With phone:    {with_phone}")
    print(f"  With LinkedIn: {with_linkedin}")
    print(f"{'\u2500'*56}\n")


# ─────────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────────

def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='Parse recruiter contacts from emails.json cache.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument('--input', default='out/emails.json', metavar='PATH',
                        help='Path to emails.json (default: out/emails.json)')
    parser.add_argument('--output-dir', default='out', metavar='DIR',
                        help='Directory for output files (default: out)')
    parser.add_argument('--filter-after', metavar='YYYY-MM-DD',
                        help='Only include emails on/after this date')
    parser.add_argument('--filter-before', metavar='YYYY-MM-DD',
                        help='Only include emails on/before this date')
    parser.add_argument('--config', default='config.toml', metavar='PATH',
                        help='Path to config.toml (default: config.toml)')
    parser.add_argument('--dry-run', action='store_true',
                        help='Print results to stdout, do not write files')
    parser.add_argument('--verbose', action='store_true',
                        help='Show per-email scoring details')
    parser.add_argument('--quiet', action='store_true',
                        help='Only print the final summary line')
    return parser


def main() -> None:
    arg_parser = build_arg_parser()
    args = arg_parser.parse_args()
    email_utils.configure_logging(verbose=args.verbose, quiet=args.quiet)

    config = email_utils.load_config(args.config)
    scoring = scoring_config_from_toml(config)

    try:
        with open(args.input, 'r', encoding='utf-8') as file_handle:
            data = json.load(file_handle)
    except FileNotFoundError:
        logger.error("emails.json not found at '%s'. Run download_emails.py first.", args.input)
        sys.exit(1)
    except json.JSONDecodeError as exc:
        logger.error("Failed to parse %s: %s", args.input, exc)
        sys.exit(1)

    emails = data.get('emails', [])
    logger.info("Loaded %d emails from %s", len(emails), args.input)

    scorer = Scorer(scoring)

    candidates, stats = process_emails(
        emails, scorer, args.filter_after, args.filter_before, args.verbose
    )

    candidates = collapse_threads(candidates)
    candidates = dedup_by_email(candidates)
    candidates.sort(key=lambda record: (-record['score'], record['name'].lower()))

    if not args.quiet:
        print_summary(candidates, stats)

    if args.dry_run:
        print(json.dumps(candidates, indent=2, ensure_ascii=False))
        return

    os.makedirs(args.output_dir, exist_ok=True)
    output_path = os.path.join(args.output_dir, 'recruiters.json')
    email_utils.atomic_write_json(output_path, candidates)
    logger.info("Saved JSON \u2192 %s", output_path)
    if not args.quiet:
        print(f"Saved {len(candidates)} recruiters \u2192 {output_path}")
