#!/usr/bin/env python3
"""
validate_emails.py — Check the integrity of the emails.json cache.

Usage:
    PYTHONPATH=src python -m validate_emails [options]

Options:
    --input PATH    Path to emails.json (default: out/emails.json)
    --verbose       Show per-email warnings instead of summary counts
    --quiet         Only print the final result line

Exit codes:
    0  No critical issues found
    1  Critical issues found (duplicate IDs, missing required fields, etc.)
    2  File not found or JSON parse error
"""

import argparse
import json
import logging
import sys
from datetime import datetime

import email_utils

logger = logging.getLogger(__name__)

REQUIRED_FIELDS = ('id', 'thread_id', 'from_email', 'subject', 'date', 'body')


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='Validate the integrity of the emails.json cache.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument('--input', default='out/emails.json', metavar='PATH',
                        help='Path to emails.json (default: out/emails.json)')
    parser.add_argument('--verbose', action='store_true',
                        help='Show per-email warnings')
    parser.add_argument('--quiet', action='store_true',
                        help='Only print the final result line')
    return parser


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def validate(data: dict, verbose: bool) -> tuple[list[str], list[str]]:
    """Validate *data* loaded from emails.json.

    Returns (critical_issues, warnings).
    Critical issues will cause a non-zero exit code.
    Warnings are informational only.
    """
    critical: list[str] = []
    warnings: list[str] = []

    metadata = data.get('metadata')
    if not metadata:
        critical.append("Missing 'metadata' block.")
    else:
        for key in ('schema_version', 'downloaded_at', 'total_count'):
            if key not in metadata:
                critical.append(f"Metadata missing required field: '{key}'")

    emails = data.get('emails')
    if emails is None:
        critical.append("Missing 'emails' key.")
        return critical, warnings

    if not isinstance(emails, list):
        critical.append("'emails' is not a list.")
        return critical, warnings

    reported_count = (metadata or {}).get('total_count', -1)
    actual_count = len(emails)
    if reported_count != -1 and reported_count != actual_count:
        warnings.append(
            f"Metadata reports {reported_count} emails but {actual_count} found."
        )

    seen_ids: dict[str, int] = {}
    missing_fields: list[tuple[int, str]] = []
    bad_dates: list[tuple[int, str]] = []
    empty_bodies: list[int] = []

    for index, email in enumerate(emails):
        if not isinstance(email, dict):
            critical.append(f"Email at index {index} is not a dict.")
            continue

        email_id = email.get('id', '')
        if not email_id:
            critical.append(f"Email at index {index} has no 'id'.")
        elif email_id in seen_ids:
            critical.append(
                f"Duplicate ID '{email_id}' at indexes {seen_ids[email_id]} and {index}."
            )
        else:
            seen_ids[email_id] = index

        for required_field in REQUIRED_FIELDS:
            if required_field not in email or email[required_field] is None:
                missing_fields.append((index, required_field))

        date_value = email.get('date', '')
        if date_value:
            try:
                datetime.strptime(date_value, '%Y-%m-%d')
            except ValueError:
                bad_dates.append((index, date_value))
        else:
            warnings.append(f"Email {email_id or index}: empty date field.")

        if not email.get('body', '').strip():
            empty_bodies.append(index)

    if missing_fields:
        for index, field_name in missing_fields[:10]:
            critical_message = f"Email at index {index}: missing required field '{field_name}'."
            critical.append(critical_message)
        if len(missing_fields) > 10:
            critical.append(f"\u2026 and {len(missing_fields) - 10} more missing-field issues.")

    if bad_dates:
        for index, date_value in bad_dates[:10]:
            critical.append(f"Email at index {index}: date '{date_value}' is not YYYY-MM-DD.")
        if len(bad_dates) > 10:
            critical.append(f"\u2026 and {len(bad_dates) - 10} more bad-date issues.")

    if empty_bodies:
        message = (
            f"{len(empty_bodies)} emails have empty bodies "
            "(may be attachment-only \u2014 not a failure)."
        )
        warnings.append(message)
        if verbose:
            for index in empty_bodies[:20]:
                warnings.append(f"  Empty body at index {index} (id={emails[index].get('id', '?')})")

    return critical, warnings


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    arg_parser = build_arg_parser()
    args = arg_parser.parse_args()
    email_utils.configure_logging(verbose=args.verbose, quiet=args.quiet)

    try:
        with open(args.input, 'r', encoding='utf-8') as file_handle:
            data = json.load(file_handle)
    except FileNotFoundError:
        print(f"ERROR: File not found: {args.input}", file=sys.stderr)
        print("Run download_emails.py first.", file=sys.stderr)
        sys.exit(2)
    except json.JSONDecodeError as exc:
        print(f"ERROR: JSON parse error in {args.input}: {exc}", file=sys.stderr)
        sys.exit(2)

    critical, warnings = validate(data, verbose=args.verbose)

    metadata = data.get('metadata', {})
    emails = data.get('emails', [])
    total = len(emails)
    dates = [
        email_entry.get('date', '')
        for email_entry in emails
        if isinstance(email_entry, dict) and email_entry.get('date')
    ]
    date_min = min(dates) if dates else 'unknown'
    date_max = max(dates) if dates else 'unknown'

    if not args.quiet:
        print(f"\n{'\u2500'*56}")
        print(f"  emails.json validation report")
        print(f"{'\u2500'*56}")
        print(f"  File:         {args.input}")
        print(f"  Total emails: {total}")
        print(f"  Date range:   {date_min} \u2013 {date_max}")
        print(f"  Downloaded:   {metadata.get('downloaded_at', 'unknown')}")
        print(f"  Schema ver:   {metadata.get('schema_version', 'unknown')}")
        print(f"{'\u2500'*56}")

        if warnings:
            print(f"\n  Warnings ({len(warnings)}):")
            for warning in warnings:
                print(f"    \u26a0  {warning}")

        if critical:
            print(f"\n  Critical issues ({len(critical)}):")
            for issue in critical:
                print(f"    \u2717  {issue}")
        else:
            print(f"\n  \u2713  No critical issues found.")

        print()

    if critical:
        print(f"FAIL: {len(critical)} critical issue(s) found in {args.input}.")
        sys.exit(1)
    else:
        print(f"OK: {total} emails, {len(warnings)} warning(s).")
        sys.exit(0)
