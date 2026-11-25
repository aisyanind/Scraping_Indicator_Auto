
import json
import os
import re
import time
from difflib import SequenceMatcher
from pathlib import Path
from html import unescape

import requests

from config import (
    BPS_API_KEY,
    BPS_API_BASE_URL,
    BPS_DEFAULT_DOMAIN,
)

try:
    from config import BPS_API_TIMEOUT
except ImportError:
    BPS_API_TIMEOUT = 30

try:
    from config import BPS_API_MAX_RETRIES
except ImportError:
    BPS_API_MAX_RETRIES = 3


class BPSAPIError(RuntimeError):
    """Kesalahan komunikasi atau pemrosesan API BPS."""


class BPSAPI:
    """
    Mesin utama Web API BPS untuk domain Kalimantan Selatan.

    Sumber var_id:
        data/bps/bps_indicator_catalog.json

    Tidak melakukan pencarian var_id ke API.
    """

    def __init__(
        self,
        api_key=None,
        domain_id=None,
        catalog_path=None,
        session=None,
        timeout=None,
    ):
        self.api_key = str(api_key or BPS_API_KEY or "").strip()
        self.domain_id = str(
            domain_id or BPS_DEFAULT_DOMAIN or "6300"
        ).strip()

        self.base_url = BPS_API_BASE_URL.rstrip("/")
        self.timeout = timeout or BPS_API_TIMEOUT
        self.max_retries = BPS_API_MAX_RETRIES

        self.catalog_path = Path(
            catalog_path or
            "data/bps/bps_indicator_catalog.json"
        )

        self.session = session or requests.Session()
        self._catalog = None

        self._last_request = 0.0

        if not self.api_key:
            raise ValueError("BPS_API_KEY belum diatur.")

        if self.domain_id != "6300":
            raise ValueError(
                "Versi awal BPSAPI hanya mendukung domain Kalsel (6300)."
            )

    # ==========================================
    # KATALOG INDIKATOR
    # ==========================================

    @staticmethod
    def normalize_text(value):
        """Membersihkan teks untuk pencocokan indikator."""

        value = unescape(str(value or ""))
        value = re.sub(r"<[^>]+>", " ", value)
        value = value.lower()
        value = re.sub(r"[^a-z0-9]+", " ", value)

        return " ".join(value.split())

    def load_catalog(self, force_reload=False):
        """Membaca katalog indikator lokal."""

        if self._catalog is not None and not force_reload:
            return self._catalog

        if not self.catalog_path.exists():
            raise BPSAPIError(
                f"Katalog tidak ditemukan: {self.catalog_path}"
            )

        try:
            with self.catalog_path.open(
                "r", encoding="utf-8-sig"
            ) as file:
                catalog = json.load(file)
        except (OSError, json.JSONDecodeError) as error:
            raise BPSAPIError(
                f"Gagal membaca katalog: {error}"
            ) from error

        if str(catalog.get("domain_id")) != self.domain_id:
            raise BPSAPIError(
                "Domain katalog tidak sesuai dengan domain API."
            )

        indicators = catalog.get("indicators")

        if not isinstance(indicators, list) or not indicators:
            raise BPSAPIError(
                "Katalog tidak memiliki daftar indikator yang valid."
            )

        self._catalog = catalog
        return catalog

    def find_indicator(self, keyword, threshold=0.75):

        query = self.normalize_text(keyword)

        if not query:
            raise ValueError("Nama indikator wajib diisi.")

        catalog = self.load_catalog()
        indicators = catalog["indicators"]

        # ======================================
        # 1. EXACT MATCH NAMA RESMI
        # ======================================

        exact_titles = [
            item for item in indicators
            if self.normalize_text(item.get("title")) == query
        ]

        if len(exact_titles) == 1:
            return exact_titles[0]

        if len(exact_titles) > 1:
            raise BPSAPIError(
                f"Nama indikator memiliki duplikasi: {keyword}"
            )

        # ======================================
        # 2. EXACT MATCH ALIAS
        # ======================================

        exact_aliases = [
            item
            for item in indicators
            if any(
                self.normalize_text(alias) == query
                for alias in item.get("aliases", [])
            )
        ]

        if len(exact_aliases) == 1:
            return exact_aliases[0]

        if len(exact_aliases) > 1:
            candidates = [
                item["title"] for item in exact_aliases
            ]

            raise BPSAPIError(
                "Alias indikator memiliki beberapa kandidat. "
                f"Perlu konfirmasi: {candidates}"
            )

        # ======================================
        # 3. FUZZY MATCHING
        # ======================================

        scored = []

        for item in indicators:
            names = [
                item.get("title", "")
            ] + item.get("aliases", [])

            best_score = 0

            for name in names:
                normalized = self.normalize_text(name)

                if not normalized:
                    continue

                score = SequenceMatcher(
                    None, query, normalized
                ).ratio()

                if query in normalized:
                    score = max(score, 0.90)

                best_score = max(best_score, score)

            if best_score >= threshold:
                scored.append((best_score, item))

        scored.sort(key=lambda x: x[0], reverse=True)

        if not scored:
            raise BPSAPIError(
                "Indikator tidak ditemukan dalam katalog. "
                "Silakan tambahkan alias atau periksa nama indikator."
            )

        if (
            len(scored) > 1
            and scored[0][0] - scored[1][0] < 0.05
        ):
            candidates = [
                item["title"]
                for score, item in scored[:5]
            ]

            raise BPSAPIError(
                "Indikator memiliki beberapa kandidat. "
                f"Perlu konfirmasi: {candidates}"
            )

        return scored[0][1]

    # ==========================================
    # HTTP REQUEST
    # ==========================================

    def _request(self, endpoint, params=None):
        """Request dengan retry dan penanganan rate limit."""
        
        url = (
            f"{self.base_url}/"
            f"{endpoint.lstrip('/')}"
            f"/key/{self.api_key}"
        )

        request_params = dict(params or {})

        for attempt in range(self.max_retries + 1):
            try:
                response = self.session.get(
                    url,
                    params=request_params,
                    timeout=self.timeout,
                )

                response.raise_for_status()
                payload = response.json()

                if not isinstance(payload, dict):
                    raise BPSAPIError(
                        "Format respons BPS tidak valid."
                    )

                if payload.get("status") != "OK":
                    raise BPSAPIError(
                        "API BPS mengembalikan status: "
                        f"{payload.get('status')}"
                    )

                return payload

            except requests.RequestException as error:
                if attempt >= self.max_retries:
                    raise BPSAPIError(
                        f"Permintaan API BPS gagal: "
                        f"{type(error).__name__}"
                    ) from error

                time.sleep(min(2 ** attempt, 8))

            except ValueError as error:
                raise BPSAPIError(
                    "Respons API BPS bukan JSON valid."
                ) from error

        raise BPSAPIError("Permintaan API BPS gagal.")

    # ==========================================
    # MEMBACA DATA PAGINATION
    # ==========================================

    @staticmethod
    def _extract_rows(payload):
        """Mengambil daftar item dari format respons list BPS."""

        data = payload.get("data")

        if (
            isinstance(data, list)
            and len(data) >= 2
            and isinstance(data[1], list)
        ):
            return data[1]

        return []

    def list_periods(self, variable_id):
        """Mengambil daftar periode untuk satu indikator."""

        endpoint = (
            f"list/model/th/domain/{self.domain_id}"
            f"/var/{variable_id}"
        )

        first = self._request(endpoint, {"page": 1})

        rows = self._extract_rows(first)

        metadata = first["data"][0] if first.get("data") else {}
        pages = int(metadata.get("pages", 1))

        for page in range(2, pages + 1):
            payload = self._request(
                endpoint,
                {"page": page},
            )

            rows.extend(self._extract_rows(payload))

        return rows

    def find_period(self, variable_id, year):
        """Mencari th_id berdasarkan tahun."""

        year = str(year).strip()

        periods = self.list_periods(variable_id)

        matches = [
            item for item in periods
            if str(item.get("th", "")).strip() == year
        ]

        if not matches:
            available = [
                str(item.get("th"))
                for item in periods
            ]

            raise BPSAPIError(
                f"Periode {year} tidak ditemukan. "
                f"Periode tersedia: {available[:20]}"
            )

        if len(matches) > 1:
            raise BPSAPIError(
                f"Periode {year} memiliki lebih dari satu ID."
            )

        return matches[0]

    # ==========================================
    # DYNAMIC TABLE
    # ==========================================

    def get_dynamic_data(
        self,
        variable_id,
        period_id,
    ):
        """Mengambil data Dynamic Table dari BPS."""

        endpoint = (
            f"list/model/data/lang/ind/domain/{self.domain_id}"
            f"/var/{variable_id}/th/{period_id}"
        )

        return self._request(endpoint)

    # ==========================================
    # PROSES LENGKAP
    # ==========================================

    def fetch_indicator(self, keyword, year):
        """
        Alur lengkap:
        nama indikator -> katalog -> var_id
        -> periode -> th_id -> Dynamic Table.
        """

        indicator = self.find_indicator(keyword)

        variable_id = indicator.get("var_id")

        if variable_id is None:
            raise BPSAPIError(
                "Indikator katalog tidak memiliki var_id."
            )

        period = self.find_period(variable_id, year)

        period_id = period.get("th_id")

        if period_id is None:
            raise BPSAPIError(
                "Data periode tidak memiliki th_id."
            )

        payload = self.get_dynamic_data(
            variable_id=variable_id,
            period_id=period_id,
        )

        if payload.get("data-availability") != "available":
            raise BPSAPIError(
                "Data indikator tidak tersedia di BPS."
            )

        return {
            "source": "BPS_API",
            "domain_id": self.domain_id,
            "indicator": indicator,
            "var_id": variable_id,
            "period": period.get("th"),
            "th_id": period_id,
            "unit": indicator.get("unit"),
            "data": payload,
        }
