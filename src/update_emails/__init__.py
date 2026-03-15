#!/usr/bin/env python3
"""
update_emails.py — Incrementally fetch new emails and append to emails.json.

Reads the last download timestamp from emails.json metadata, then fetches
only emails newer than that date (with a 1-day overlap buffer to avoid
missing boundary emails due to Gmail's calendar-day filtering).

Usage:
    PYTHONPATH=src python -m update_emails [options]

Options:
    --input PATH          Path to emails.json (default: out/emails.json)
    --output-dir DIR      Directory for updated emails.json (default: same as input)
    --credentials PATH    Path to OAuth credentials.json (default: credentials.json)
    --token PATH          Path to token.json (default: token.json)
    --auto-init           If emails.json doesn't exist, run a full download instead
                          of prompting
    --verbose             Show DEBUG-level log output
    --quiet               Show only warnings and errors

Design note:
    The cache is append-only. Server-side deletions are not synced (intentional).
    The 1-day overlap buffer means some emails will be re-fetched; the
    deduplication step silently discards them.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone

import email_utils
from download_emails import (
    build_query,
    fetch_message_ids,
    fetch_full_messages,
    message_to_record,
    SCHEMA_VERSION,
)

logger = logging.getLogger(__name__)

OVERLAP_DAYS = 1


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='Incrementally update emails.json with new Gmail messages.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument('--input', default='out/emails.json', metavar='PATH',
                        help='Path to emails.json (default: out/emails.json)')
    parser.add_argument('--output-dir', default=None, metavar='DIR',
                        help='Directory for output (default: same directory as --input)')
    parser.add_argument('--credentials', default='credentials.json', metavar='PATH',
                        help='Path to OAuth credentials.json')
    parser.add_argument('--token', default='token.json', metavar='PATH',
                        help='Path to token.json')
    parser.add_argument('--auto-init', action='store_true',
                        help='Run full download if emails.json does not exist')
    parser.add_argument('--verbose', action='store_true')
    parser.add_argument('--quiet', action='store_true')
    return parser


# ---------------------------------------------------------------------------
# Core logic
# ---------------------------------------------------------------------------

def load_existing_cache(path: str) -> tuple[dict, set[str]]:
    """Load emails.json and return (data_dict, set_of_existing_ids)."""
    with open(path, 'r', encoding='utf-8') as file_handle:
        data = json.load(file_handle)
    existing_ids = {
        email_entry['id']
        for email_entry in data.get('emails', [])
        if isinstance(email_entry, dict)
    }
    return data, existing_ids


def derive_after_date(metadata: dict) -> str:
    """Return the --after date to use, applying the overlap buffer.

    Uses downloaded_at from metadata minus OVERLAP_DAYS.  Falls back to
    date_max if downloaded_at is missing, and to an empty string if neither
    is available (which fetches everything).
    """
    timestamp = metadata.get('downloaded_at', '') or metadata.get('date_max', '')
    if not timestamp:
        return ''

    try:
        if 'T' in timestamp:
            parsed_date = datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
        else:
            parsed_date = datetime.strptime(timestamp, '%Y-%m-%d').replace(tzinfo=timezone.utc)
    except ValueError:
        logger.warning("Could not parse timestamp '%s' from metadata.", timestamp)
        return ''

    buffered_date = parsed_date - timedelta(days=OVERLAP_DAYS)
    return buffered_date.strftime('%Y-%m-%d')


def _run_full_download(args) -> None:
    """Run the full download pipeline directly (no subprocess)."""
    from download_emails import main as download_main

    output_dir = args.output_dir
    if output_dir is None:
        output_dir = os.path.dirname(os.path.abspath(args.input)) or '.'

    sys.argv = [
        'download_emails.py',
        '--output-dir', output_dir,
        '--credentials', args.credentials,
        '--token', args.token,
    ]
    if args.verbose:
        sys.argv.append('--verbose')
    if args.quiet:
        sys.argv.append('--quiet')

    download_main()


def main() -> None:
    arg_parser = build_arg_parser()
    args = arg_parser.parse_args()
    email_utils.configure_logging(verbose=args.verbose, quiet=args.quiet)

    input_path = args.input
    if args.output_dir:
        output_path = os.path.join(args.output_dir, 'emails.json')
    else:
        output_path = input_path

    if not os.path.exists(input_path):
        if args.auto_init:
            logger.info("emails.json not found. Running full download (--auto-init).")
            _run_full_download(args)
            return
        else:
            print(
                f"ERROR: {input_path} not found.\n"
                "Run download_emails.py first, or pass --auto-init to download automatically.",
                file=sys.stderr,
            )
            sys.exit(1)

    try:
        existing_data, existing_ids = load_existing_cache(input_path)
    except (json.JSONDecodeError, KeyError) as exc:
        logger.error("Failed to load %s: %s", input_path, exc)
        sys.exit(1)

    metadata = existing_data.get('metadata', {})
    existing_emails = existing_data.get('emails', [])
    logger.info("Loaded %d existing emails from %s.", len(existing_emails), input_path)

    after_date = derive_after_date(metadata)
    if after_date:
        logger.info("Fetching emails after %s (overlap buffer: %d day(s)).", after_date, OVERLAP_DAYS)
    else:
        logger.warning("No previous download timestamp found. Fetching all emails.")

    try:
        service = email_utils.get_gmail_service(
            credentials_path=args.credentials,
            token_path=args.token,
        )
    except FileNotFoundError as exc:
        logger.error(str(exc))
        sys.exit(1)

    config = email_utils.load_config()
    download_config = config.get('download', {})
    fetch_batch_size = download_config.get('fetch_batch_size', 10)
    max_body_chars = download_config.get('max_body_chars', 0)

    query = build_query(after=after_date, before=None, config=config)
    all_fetched_ids = fetch_message_ids(service, query, max_results=None)
    logger.info("Found %d message IDs in Gmail for the fetch window.", len(all_fetched_ids))

    new_ids = [message_id for message_id in all_fetched_ids if message_id not in existing_ids]
    duplicates_skipped = len(all_fetched_ids) - len(new_ids)
    if duplicates_skipped:
        logger.info("Skipping %d already-cached IDs.", duplicates_skipped)

    if not new_ids:
        logger.info("No new emails to fetch.")
        print("Already up to date. No new emails.")
        return

    logger.info("Fetching %d new messages \u2026", len(new_ids))

    raw_messages = fetch_full_messages(service, new_ids, args.token, fetch_batch_size)

    new_records: list[dict] = []
    for raw_message in raw_messages:
        record = message_to_record(raw_message, max_body_chars=max_body_chars)
        if record and record['id'] not in existing_ids:
            new_records.append(record)
            existing_ids.add(record['id'])

    if not new_records:
        print("No valid new records after parsing. Cache unchanged.")
        return

    merged_emails = existing_emails + new_records

    dates = [
        email_entry.get('date', '')
        for email_entry in merged_emails
        if isinstance(email_entry, dict) and email_entry.get('date')
    ]
    date_min = min(dates) if dates else metadata.get('date_min', '')
    date_max = max(dates) if dates else metadata.get('date_max', '')

    updated_metadata = {
        **metadata,
        'date_max': date_max,
        'date_min': date_min,
        'downloaded_at': datetime.now(timezone.utc).isoformat(),
        'schema_version': SCHEMA_VERSION,
        'total_count': len(merged_emails),
    }

    updated_data = {
        'emails': merged_emails,
        'metadata': updated_metadata,
    }

    os.makedirs(os.path.dirname(os.path.abspath(output_path)) or '.', exist_ok=True)
    email_utils.atomic_write_json(output_path, updated_data)

    logger.info("Appended %d new emails. Total: %d. Written to %s.",
                len(new_records), len(merged_emails), output_path)
    print(
        f"\nDone. Added {len(new_records)} new email(s). "
        f"Total: {len(merged_emails)} ({output_path})"
    )
    if date_max:
        print(f"Most recent email: {date_max}")
