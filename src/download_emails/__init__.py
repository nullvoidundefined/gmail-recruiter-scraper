#!/usr/bin/env python3
"""
download_emails.py — Bulk-download Gmail messages to a local JSON cache.

Usage:
    PYTHONPATH=src python -m download_emails [options]

Options:
    --after YYYY-MM-DD    Only fetch emails on or after this date
    --before YYYY-MM-DD   Only fetch emails on or before this date
    --max-results N       Stop after N emails (useful for smoke-testing)
    --output-dir DIR      Directory to write emails.json (default: "out")
    --credentials PATH    Path to credentials.json (default: credentials.json)
    --token PATH          Path to token.json (default: token.json)
    --verbose             Show DEBUG-level log output
    --quiet               Show only warnings and errors

Output:
    <output-dir>/emails.json
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone

import email_utils

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1

_DEFAULT_QUERY = (
    '"recruiter" OR "hiring" OR "opportunity" OR "role" OR '
    '"position" OR "job opening" OR "staffing" OR "engineer" OR '
    '"developer" OR "software" OR "talent"'
)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description='Download Gmail messages to a local JSON cache (emails.json).',
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument('--after', metavar='YYYY-MM-DD',
                        help='Only fetch emails on or after this date')
    parser.add_argument('--before', metavar='YYYY-MM-DD',
                        help='Only fetch emails on or before this date')
    parser.add_argument('--max-results', type=int, default=None, metavar='N',
                        help='Stop after N emails (leave blank for all)')
    parser.add_argument('--output-dir', default='out', metavar='DIR',
                        help='Directory to write emails.json (default: out)')
    parser.add_argument('--credentials', default='credentials.json', metavar='PATH',
                        help='Path to OAuth credentials.json')
    parser.add_argument('--token', default='token.json', metavar='PATH',
                        help='Path to token.json (created on first run)')
    parser.add_argument('--verbose', action='store_true', help='Show DEBUG output')
    parser.add_argument('--quiet', action='store_true', help='Show only warnings/errors')
    return parser


# ---------------------------------------------------------------------------
# Gmail query builder
# ---------------------------------------------------------------------------

def build_query(
    after: str | None,
    before: str | None,
    config: dict | None = None,
) -> str:
    """Build the Gmail search query string.

    *config* is the parsed config dict (from email_utils.load_config).
    If not provided, falls back to the built-in default query.
    """
    if config is None:
        config = email_utils.load_config()

    gmail_query = config.get('download', {}).get('gmail_query', _DEFAULT_QUERY)
    parts = [gmail_query]

    if after:
        parts.append(f'after:{after.replace("-", "/")}')
    if before:
        parts.append(f'before:{before.replace("-", "/")}')

    return ' '.join(parts)


# ---------------------------------------------------------------------------
# Core download logic
# ---------------------------------------------------------------------------

def fetch_message_ids(service, query: str, max_results: int | None) -> list[str]:
    """Return all message IDs matching *query*, paginating as needed."""
    message_ids: list[str] = []
    seen_ids: set[str] = set()
    page_token = None
    page_number = 0

    logger.info("Searching Gmail: %s", query)

    while True:
        if max_results is not None and len(message_ids) >= max_results:
            break

        page_size = 500
        if max_results is not None:
            page_size = min(500, max_results - len(message_ids))

        params = dict(userId='me', q=query, maxResults=page_size)
        if page_token:
            params['pageToken'] = page_token

        try:
            result = service.users().messages().list(**params).execute()
        except Exception as exc:
            logger.error("Error listing messages (page %d): %s", page_number, exc)
            break

        page_messages = result.get('messages', [])
        if not page_messages:
            break

        new_ids = [message['id'] for message in page_messages if message['id'] not in seen_ids]
        message_ids.extend(new_ids)
        seen_ids.update(new_ids)

        page_number += 1
        logger.info("  Page %d: %d new IDs (total so far: %d)", page_number, len(new_ids), len(message_ids))

        page_token = result.get('nextPageToken')
        if not page_token:
            break

    return message_ids


def _fetch_single_message(service, message_id: str, max_retries: int = 5) -> dict | None:
    """Fetch one message with exponential back-off on 429 / rate-limit errors."""
    for attempt in range(max_retries):
        try:
            return service.users().messages().get(
                userId='me', id=message_id, format='full'
            ).execute()
        except Exception as exc:
            error_text = str(exc)
            if 'rateLimitExceeded' in error_text or '429' in error_text:
                wait = 2 ** (attempt + 1)
                logger.warning(
                    "Rate limit on message %s (attempt %d/%d). Waiting %ds \u2026",
                    message_id, attempt + 1, max_retries, wait,
                )
                time.sleep(wait)
            else:
                logger.warning("Error fetching message %s: %s", message_id, exc)
                return None
    logger.error("Gave up fetching message %s after %d attempts.", message_id, max_retries)
    return None


def fetch_full_messages(
    service,
    message_ids: list[str],
    token_path: str,
    fetch_batch_size: int = 10,
) -> list[dict]:
    """Fetch full message content for *message_ids* using batch HTTP requests.

    Refreshes the OAuth token before each batch to guard against 1-hour expiry.
    Any messages that return 429 inside the batch callback are collected and
    retried individually with exponential back-off (they are NOT silently dropped).
    Returns a list of raw Gmail API message dicts.
    """
    messages: list[dict] = []
    total = len(message_ids)

    for batch_start in range(0, total, fetch_batch_size):
        email_utils.refresh_token_if_needed(token_path)

        batch_ids = message_ids[batch_start:batch_start + fetch_batch_size]
        batch_end = min(batch_start + fetch_batch_size, total)
        logger.info("Fetching messages %d\u2013%d of %d \u2026", batch_start + 1, batch_end, total)

        batch_messages: list[dict] = []
        rate_limited_ids: list[str] = []

        for attempt in range(3):
            batch_messages = []
            rate_limited_ids = []

            def _callback(request_id, response, exception,
                          _rate_limited=rate_limited_ids, _batch_messages=batch_messages):
                if exception:
                    error_text = str(exception)
                    if 'rateLimitExceeded' in error_text or '429' in error_text:
                        _rate_limited.append(request_id)
                    else:
                        logger.warning("Error fetching message %s: %s", request_id, exception)
                elif response:
                    _batch_messages.append(response)

            batch_request = service.new_batch_http_request()
            for message_id in batch_ids:
                batch_request.add(
                    service.users().messages().get(userId='me', id=message_id, format='full'),
                    callback=_callback,
                    request_id=message_id,
                )

            try:
                batch_request.execute()
                break
            except Exception as exc:
                if 'rateLimitExceeded' in str(exc) or '429' in str(exc):
                    wait = 2 ** (attempt + 1)
                    logger.warning("Batch-level rate limit. Waiting %ds before retry \u2026", wait)
                    time.sleep(wait)
                else:
                    logger.error("Batch fetch error: %s", exc)
                    break

        messages.extend(batch_messages)

        if rate_limited_ids:
            logger.info(
                "  %d message(s) were rate-limited in batch; retrying individually \u2026",
                len(rate_limited_ids),
            )
            time.sleep(2)
            for message_id in rate_limited_ids:
                result = _fetch_single_message(service, message_id)
                if result:
                    messages.append(result)
                time.sleep(0.3)

        if batch_end < total:
            time.sleep(1.0)

    return messages


# ---------------------------------------------------------------------------
# Message → cache record conversion
# ---------------------------------------------------------------------------

def message_to_record(message: dict, max_body_chars: int = 0) -> dict | None:
    """Convert a raw Gmail API message dict into a flat cache record.

    When *max_body_chars* > 0, the body is truncated to that many characters
    to keep the cache file compact.  Recruiter signals are almost always in
    the first few paragraphs, so 2000-5000 chars is typically sufficient.
    Set to 0 (default) to store the full body.

    Returns None if the message cannot be parsed (missing payload/headers).
    """
    try:
        payload = message.get('payload', {})
        raw_headers = payload.get('headers', [])
        headers = {header['name'].lower(): header['value'] for header in raw_headers}

        from_raw = (
            headers.get('from', '')
            or headers.get('x-original-from', '')
            or headers.get('sender', '')
            or headers.get('reply-to', '')
        )
        if not from_raw:
            from_raw = headers.get('return-path', '')

        email_addr, name = email_utils.parse_from_header(from_raw)

        if not email_addr:
            logger.debug("Skipping message %s \u2014 no From address", message.get('id'))
            return None

        subject = headers.get('subject', '')
        date_raw = headers.get('date', '')
        date_iso = email_utils.parse_date_to_iso(date_raw)

        body = email_utils.get_plain_text_body(message)
        if max_body_chars > 0 and len(body) > max_body_chars:
            body = body[:max_body_chars]

        return {
            'body': body,
            'date': date_iso or '',
            'date_raw': date_raw,
            'from_email': email_addr,
            'from_name': name or '',
            'from_raw': from_raw,
            'id': message['id'],
            'subject': subject,
            'thread_id': message.get('threadId', ''),
        }
    except Exception as exc:
        logger.warning("Failed to parse message %s: %s", message.get('id', '?'), exc)
        return None


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    arg_parser = build_arg_parser()
    args = arg_parser.parse_args()

    email_utils.configure_logging(verbose=args.verbose, quiet=args.quiet)

    logger.info("Authenticating with Gmail \u2026")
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

    query = build_query(args.after, args.before, config)

    message_ids = fetch_message_ids(service, query, args.max_results)
    if not message_ids:
        logger.warning("No messages found for query.")
        sys.exit(0)

    logger.info("Found %d message IDs. Fetching full content \u2026", len(message_ids))

    raw_messages = fetch_full_messages(
        service, message_ids, args.token, fetch_batch_size
    )
    logger.info("Downloaded %d raw messages.", len(raw_messages))

    records: dict[str, dict] = {}
    skipped = 0
    for raw_message in raw_messages:
        record = message_to_record(raw_message, max_body_chars=max_body_chars)
        if record is None:
            skipped += 1
            continue
        records[record['id']] = record

    if skipped:
        logger.info("Skipped %d messages (missing From or parse error).", skipped)

    record_list = list(records.values())
    logger.info("Unique records: %d", len(record_list))

    dates = [record['date'] for record in record_list if record.get('date')]
    date_min = min(dates) if dates else ''
    date_max = max(dates) if dates else ''

    output = {
        'emails': record_list,
        'metadata': {
            'after': args.after or '',
            'before': args.before or '',
            'date_max': date_max,
            'date_min': date_min,
            'downloaded_at': datetime.now(timezone.utc).isoformat(),
            'query': query,
            'schema_version': SCHEMA_VERSION,
            'total_count': len(record_list),
        },
    }

    os.makedirs(args.output_dir, exist_ok=True)
    output_path = os.path.join(args.output_dir, 'emails.json')
    email_utils.atomic_write_json(output_path, output)

    logger.info(
        "Saved %d emails to %s (date range: %s \u2013 %s)",
        len(record_list), output_path, date_min or 'unknown', date_max or 'unknown',
    )
    print(f"\nDone. {len(record_list)} emails saved to {output_path}")
    if date_min or date_max:
        print(f"Date range: {date_min} \u2013 {date_max}")
