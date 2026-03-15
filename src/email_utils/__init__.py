#!/usr/bin/env python3
"""
email_utils.py — Shared utilities for the Gmail Recruiter Parser toolkit.

Provides: Gmail auth, email body extraction, From-header parsing (RFC 2047),
phone/LinkedIn/company extraction, date normalization, atomic file writes,
and logging setup.
"""

import base64
import json
import logging
import os
import re
import sys
import tempfile
from datetime import datetime
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime
from typing import Optional, Tuple

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient import discovery

SCOPES = ['https://www.googleapis.com/auth/gmail.readonly']

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------

def get_gmail_service(
    credentials_path: str = 'credentials.json',
    token_path: str = 'token.json',
):
    """Authenticate with the Gmail API and return a service object.

    Refreshes expired tokens automatically. If no token exists yet, opens a
    browser OAuth flow.  Call this function at the start of each script and
    again before long-running batch operations (token TTL is ~1 hour).
    """
    credentials = None

    if os.path.exists(token_path):
        credentials = Credentials.from_authorized_user_file(token_path, SCOPES)

    if not credentials or not credentials.valid:
        if credentials and credentials.expired and credentials.refresh_token:
            logger.debug("Refreshing expired OAuth token.")
            credentials.refresh(Request())
        else:
            if not os.path.exists(credentials_path):
                raise FileNotFoundError(
                    f"{credentials_path} not found.\n"
                    "Download OAuth credentials from Google Cloud Console and save as "
                    f"'{credentials_path}'."
                )
            flow = InstalledAppFlow.from_client_secrets_file(credentials_path, SCOPES)
            credentials = flow.run_local_server(port=0)

        with open(token_path, 'w') as file_handle:
            file_handle.write(credentials.to_json())
        logger.debug("Token saved to %s", token_path)

    return discovery.build('gmail', 'v1', credentials=credentials)


def refresh_token_if_needed(token_path: str = 'token.json') -> None:
    """Refresh the stored OAuth token if it is expired or about to expire.

    Call this before each API batch to prevent mid-run token expiration.
    Safe to call even when the token is still valid.
    """
    if not os.path.exists(token_path):
        return
    credentials = Credentials.from_authorized_user_file(token_path, SCOPES)
    if credentials.expired and credentials.refresh_token:
        logger.debug("Pre-batch token refresh.")
        credentials.refresh(Request())
        with open(token_path, 'w') as file_handle:
            file_handle.write(credentials.to_json())


# ---------------------------------------------------------------------------
# Email body extraction
# ---------------------------------------------------------------------------

def get_plain_text_body(message: dict) -> str:
    """Return the plain-text body of a Gmail API message dict.

    Handles:
    - Simple (non-multipart) messages with body.data
    - Multipart messages (text/plain preferred over text/html)
    - Nested multipart structures (recursed one level deep)
    """
    payload = message.get('payload', {})
    return _extract_body_from_payload(payload)


def _extract_body_from_payload(payload: dict) -> str:
    mime_type = payload.get('mimeType', '')

    if 'body' in payload and 'data' in payload['body']:
        if mime_type in ('text/plain', '') or not mime_type:
            return _b64_decode(payload['body']['data'])
        if mime_type == 'text/html':
            return _b64_decode(payload['body']['data'])

    parts = payload.get('parts', [])
    if not parts:
        return ''

    for part in parts:
        if part.get('mimeType') == 'text/plain':
            data = part.get('body', {}).get('data', '')
            if data:
                return _b64_decode(data)

    for part in parts:
        if part.get('mimeType', '').startswith('multipart/'):
            result = _extract_body_from_payload(part)
            if result:
                return result

    for part in parts:
        data = part.get('body', {}).get('data', '')
        if data:
            return _b64_decode(data)

    return ''


def _b64_decode(data: str) -> str:
    try:
        return base64.urlsafe_b64decode(data).decode('utf-8', errors='replace')
    except Exception:
        return ''


# ---------------------------------------------------------------------------
# From-header parsing (RFC 2047 encoded words)
# ---------------------------------------------------------------------------

def parse_from_header(from_header: str) -> Tuple[Optional[str], Optional[str]]:
    """Parse a raw From header into (email_address, display_name).

    Handles:
    - Plain ``user@example.com``
    - ``"Display Name" <user@example.com>``
    - RFC 2047 encoded words: ``=?UTF-8?Q?Name?= <user@example.com>``

    Returns (email, name) — either may be None if not found.
    """
    if not from_header:
        return None, None

    try:
        decoded = str(make_header(decode_header(from_header)))
    except Exception:
        decoded = from_header

    match = re.match(r'^(.*?)\s*<([^>]+)>\s*$', decoded)
    if match:
        name = match.group(1).strip().strip('"\'')
        email = match.group(2).strip()
        return email or None, name or None

    email_match = re.search(r'[\w.%+\-]+@[\w.\-]+\.[a-zA-Z]{2,}', decoded)
    if email_match:
        return email_match.group(0), None

    return None, None


# ---------------------------------------------------------------------------
# Contact detail extractors
# ---------------------------------------------------------------------------

_PHONE_PATTERNS = [
    r'\+1[-.\s]?\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}',
    r'\(?\d{3}\)?[-.\s]?\d{3}[-.\s]?\d{4}',
]

def extract_phone(body: str) -> Optional[str]:
    """Return the first phone number found in *body*, or None."""
    for pattern in _PHONE_PATTERNS:
        match = re.search(pattern, body)
        if match:
            return match.group(0).strip()
    return None


def extract_linkedin(body: str) -> Optional[str]:
    """Return the first LinkedIn profile URL found in *body*, or None."""
    match = re.search(r'https?://(?:www\.)?linkedin\.com/in/[\w\-]+', body)
    return match.group(0) if match else None


def extract_company(email_addr: str, body: str = '') -> Optional[str]:
    """Best-effort company name extraction.

    Priority:
    1. Explicit mention in body: "at Acme Corp", "Acme Corp is hiring"
    2. Derive from email domain (strip TLD, title-case)
    """
    patterns = [
        r'(?:at|with|from)\s+([A-Z][a-zA-Z0-9\s&,\.]+?)(?:\s+is\b|\s+are\b|[,\.!]|$)',
        r'([A-Z][a-zA-Z0-9\s&]+?)\s+(?:is\s+(?:looking|hiring)|has\s+an?\s+opening)',
    ]
    for pattern in patterns:
        match = re.search(pattern, body)
        if match:
            candidate = match.group(1).strip().rstrip('.,')
            if 3 < len(candidate) < 60:
                return candidate

    try:
        domain = email_addr.split('@')[1]
        name = re.sub(r'\.(com|io|co|net|org|ai|dev|tech)$', '', domain, flags=re.I)
        name = name.split('.')[-1]
        if name:
            return name.replace('-', ' ').title()
    except (IndexError, AttributeError):
        pass

    return None


# ---------------------------------------------------------------------------
# Date utilities
# ---------------------------------------------------------------------------

def parse_date_to_iso(date_str: str) -> Optional[str]:
    """Parse an RFC 2822 email date string to ISO 8601 (YYYY-MM-DD).

    Returns None if parsing fails.
    """
    if not date_str:
        return None
    try:
        return parsedate_to_datetime(date_str).strftime('%Y-%m-%d')
    except Exception:
        pass

    for date_format in ('%a, %d %b %Y %H:%M:%S %z', '%d %b %Y %H:%M:%S %z'):
        try:
            return datetime.strptime(date_str.strip(), date_format).strftime('%Y-%m-%d')
        except ValueError:
            continue

    return None


def parse_iso_date(date_str: str) -> Optional[datetime]:
    """Parse a YYYY-MM-DD string into a datetime. Returns None on failure."""
    if not date_str:
        return None
    try:
        return datetime.strptime(date_str, '%Y-%m-%d')
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Config loading (single source of truth for TOML import + caching)
# ---------------------------------------------------------------------------

_cached_config: Optional[dict] = None


def load_config(config_path: Optional[str] = None) -> dict:
    """Load config.toml once and cache the result for subsequent calls.

    Falls back to an empty dict if the file is missing or unparseable.
    Pass *config_path* on the first call; later calls return the cached value.
    """
    global _cached_config
    if _cached_config is not None:
        return _cached_config

    if config_path is None:
        project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
        config_path = os.path.join(project_root, 'config.toml')

    try:
        if sys.version_info >= (3, 11):
            import tomllib
        else:
            import tomli as tomllib  # type: ignore[no-redef]
        with open(config_path, 'rb') as file_handle:
            _cached_config = tomllib.load(file_handle)
    except FileNotFoundError:
        logger.warning("config.toml not found at %s — using built-in defaults.", config_path)
        _cached_config = {}
    except Exception as exc:
        logger.warning("Could not load config.toml: %s — using built-in defaults.", exc)
        _cached_config = {}

    return _cached_config


def reset_config_cache() -> None:
    """Clear the cached config so the next ``load_config()`` re-reads disk."""
    global _cached_config
    _cached_config = None


# ---------------------------------------------------------------------------
# Atomic file writes
# ---------------------------------------------------------------------------

def atomic_write_json(path: str, data: object, indent: int = 2) -> None:
    """Write *data* as JSON to *path* atomically (temp file → rename).

    Prevents cache corruption on interrupted writes.
    """
    dir_name = os.path.dirname(os.path.abspath(path))
    os.makedirs(dir_name, exist_ok=True)
    file_descriptor, temp_path = tempfile.mkstemp(dir=dir_name, suffix='.tmp')
    try:
        with os.fdopen(file_descriptor, 'w', encoding='utf-8') as file_handle:
            json.dump(data, file_handle, indent=indent, ensure_ascii=False)
        os.replace(temp_path, path)
    except Exception:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------

def configure_logging(verbose: bool = False, quiet: bool = False) -> None:
    """Configure root logger based on verbosity flags.

    verbose → DEBUG, quiet → WARNING, default → INFO.
    """
    if verbose:
        level = logging.DEBUG
    elif quiet:
        level = logging.WARNING
    else:
        level = logging.INFO

    logging.basicConfig(
        level=level,
        format='%(asctime)s  %(levelname)-8s  %(message)s',
        datefmt='%H:%M:%S',
        stream=sys.stderr,
    )
