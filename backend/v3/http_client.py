from __future__ import annotations

import datetime as dt
import os
from typing import Any

import requests

INMET_STATIONS_URL = "https://apitempo.inmet.gov.br/estacoes/T"
INMET_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/151 Safari/537.36"
INMET_HEADERS = {
    "User-Agent": INMET_USER_AGENT,
    "Accept": "application/json,text/plain,*/*",
}


def request_headers_with_inmet_token() -> dict[str, str]:
    headers = dict(INMET_HEADERS)
    token = (os.environ.get("INMET_TOKEN") or os.environ.get("AGROBR_INMET_TOKEN") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def fetch_inmet_json(url: str, timeout: int = 35) -> Any:
    response = requests.get(url, headers=request_headers_with_inmet_token(), timeout=timeout)
    if response.status_code == 204 or not response.content:
        return []
    response.raise_for_status()
    return response.json()


def safe_float(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value).strip().replace(",", ".")
    if text.lower() in {"", "null", "none", "nan", "-9999", "-9999.0", "9999", "9999.0"}:
        return None
    try:
        number = float(text)
    except (TypeError, ValueError):
        return None
    if abs(number) >= 9990:
        return None
    return number


def inmet_normalize_hour(value: Any) -> str:
    digits = "".join(char for char in str(value or "") if char.isdigit())
    return (digits or "0000").zfill(4)[-4:]


def inmet_record_datetime_utc(record: dict[str, Any]) -> dt.datetime | None:
    date_text = str(record.get("DT_MEDICAO") or "").strip()
    if not date_text:
        return None
    hour_text = inmet_normalize_hour(record.get("HR_MEDICAO"))
    try:
        return dt.datetime.strptime(
            f"{date_text} {hour_text}", "%Y-%m-%d %H%M"
        ).replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None
