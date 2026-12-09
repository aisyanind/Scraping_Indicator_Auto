
import base64
import binascii
import json
import os
import re
import time
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import unquote, urlparse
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
        # 3. FUZZY MATCHING
        # ======================================

        scored = []

        for item in indicators:
            # Katalog hanya menggunakan title asli dari metadata API BPS.
            # Alias manual tidak menjadi sumber pencarian.
            normalized = self.normalize_text(item.get("title", ""))

            if not normalized:
                continue

            best_score = SequenceMatcher(
                None, query, normalized
            ).ratio()

            if query in normalized:
                best_score = max(best_score, 0.90)

            if best_score >= threshold:
                scored.append((best_score, item))

        scored.sort(key=lambda x: x[0], reverse=True)

        if not scored:
            raise BPSAPIError(
                "Indikator tidak ditemukan dalam metadata katalog API BPS. "
                "Periksa URL tabel atau judul indikator yang dimasukkan."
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

    @staticmethod
    def parse_statistics_table_url(url):
        """Parse URL tabel BPS, termasuk ID opaque yang bukan var_id langsung."""
        parsed = urlparse(str(url or ""))
        host = (parsed.hostname or "").lower()
        if not (host == "bps.go.id" or host.endswith(".bps.go.id")):
            raise BPSAPIError("URL tabel statistik BPS tidak valid: domain bukan BPS.")

        segments = [part for part in parsed.path.split("/") if part]
        try:
            marker = segments.index("statistics-table")
            table_type_id = segments[marker + 1]
            encoded_id = segments[marker + 2]
        except (ValueError, IndexError) as error:
            raise BPSAPIError(
                "URL tidak memiliki pola /statistics-table/<jenis>/<id>/judul."
            ) from error

        slug = ""
        if marker + 3 < len(segments):
            slug = unquote(segments[marker + 3]).removesuffix(".html")
            slug = slug.replace("-", " ").replace("_", " ").strip()
            slug = re.sub(r"\s+", " ", slug)

        decoded = None
        try:
            padded = encoded_id + ("=" * (-len(encoded_id) % 4))
            decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        except (ValueError, UnicodeDecodeError, binascii.Error):
            # Sebagian URL BPS memakai identifier opaque; slug tetap dapat
            # dipakai untuk pencocokan terhadap title metadata API.
            decoded = None

        id_parts = decoded.split("#") if decoded else []
        variable_id = int(id_parts[0]) if id_parts and id_parts[0].isdigit() else None

        return {
            "var_id": variable_id,
            "table_type_id": id_parts[1] if len(id_parts) > 1 else table_type_id,
            "decoded_id": decoded,
            "encoded_id": encoded_id,
            "slug": slug,
            "is_opaque": variable_id is None,
        }

    @staticmethod
    def _title_match_score(slug, title, requested_title=""):
        """Skor kemiripan murni antara slug URL dan title metadata API BPS.

        requested_title sengaja tidak digunakan untuk indikator umum.
        Nama indikator dari input hanya dipakai kemudian oleh normalizer
        khusus untuk memilih kategori Industri Pengolahan.
        """
        slug_norm = BPSAPI.normalize_text(slug)
        title_norm = BPSAPI.normalize_text(title)
        if not slug_norm or not title_norm:
            return 0.0

        sequence_score = SequenceMatcher(None, slug_norm, title_norm).ratio()
        stop = {
            "dan", "di", "ke", "dari", "menurut", "yang", "pada",
            "provinsi", "seri", "tahun",
        }
        slug_tokens = set(slug_norm.split()) - stop
        title_tokens = set(title_norm.split()) - stop
        overlap = slug_tokens & title_tokens

        # Coverage slug diberi bobot terbesar agar istilah pembeda yang
        # benar-benar tertulis di URL (mis. "per kapita") menentukan kandidat.
        slug_coverage = len(overlap) / max(1, len(slug_tokens))
        title_coverage = len(overlap) / max(1, len(title_tokens))

        return (
            0.25 * sequence_score
            + 0.60 * slug_coverage
            + 0.15 * title_coverage
        )

    def find_indicator_from_url(self, url, requested_title=""):
        """Resolve metadata dari URL: var_id langsung, atau kemiripan slug URL.

        requested_title dipertahankan pada signature untuk kompatibilitas,
        tetapi tidak memengaruhi pemilihan metadata indikator umum.
        """
        url_info = self.parse_statistics_table_url(url)
        if url_info.get("var_id") is not None:
            indicator = self.find_indicator_by_id(url_info["var_id"])
            return {**indicator, "_url_info": url_info}

        slug = url_info.get("slug", "")
        if not slug:
            raise BPSAPIError("ID URL opaque dan slug judul tidak tersedia.")

        scored = []
        slug_norm = self.normalize_text(slug)
        requested_norm = self.normalize_text(requested_title)
        is_composite_ratio = bool(re.search(r"\b(?:rasio|per kapita|terhadap)\b", requested_norm))
        wants_percentage = (
            not is_composite_ratio
            and bool(re.search(r"%|\bpersen(?:tase)?\b|\btingkat\b", str(requested_title or ""), re.I))
        )
        wants_count = (
            not is_composite_ratio
            and bool(re.search(r"\bjumlah\b|\btotal\b", requested_norm))
        )
        for item in self.load_catalog()["indicators"]:
            title = item.get("title", "")
            url_score = self._title_match_score(slug, title)
            if url_score < 0.48:
                continue
            score = url_score
            title_norm = self.normalize_text(title)

            # Penalti jika katalog memuat pendekatan/dimensi berbeda dari slug URL.
            for qualifier in (
                "distribusi",
                "laju pertumbuhan",
                "triwulanan",
                "pengeluaran",
                "konstan",
                "per kapita",
                "kabupaten kota",
            ):
                if qualifier in title_norm and qualifier not in slug_norm:
                    score -= 0.25

            if requested_norm and not is_composite_ratio:
                request_score = self._title_match_score(requested_title, title)
                score = 0.72 * url_score + 0.28 * request_score
                if wants_percentage:
                    score += 0.18 if "persentase" in title_norm or "persen" in title_norm else -0.12
                    if "jumlah" in title_norm or "garis kemiskinan" in title_norm:
                        score -= 0.18
                if wants_count:
                    score += 0.15 if "jumlah" in title_norm or "total" in title_norm else -0.10
            scored.append((score, item))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        if not scored:
            raise BPSAPIError(
                f"Judul URL tidak cocok dengan metadata katalog API BPS: {slug!r}."
            )

        if len(scored) > 1 and (scored[0][0] - scored[1][0]) < 0.06:
            candidates = [item.get("title") for _, item in scored[:5]]
            raise BPSAPIError(
                "Judul URL masih ambigu jika hanya menggunakan metadata URL. "
                f"Kandidat: {candidates}"
            )

        return {
            **scored[0][1],
            "_url_info": url_info,
            "_title_match_score": scored[0][0],
        }

    def find_indicator_by_id(self, variable_id):
        """Mengambil indikator berdasarkan var_id yang eksplisit."""
        matches = [
            item for item in self.load_catalog()["indicators"]
            if str(item.get("var_id")) == str(variable_id)
        ]
        if not matches:
            raise BPSAPIError(
                f"var_id {variable_id} dari URL tidak ditemukan dalam katalog domain {self.domain_id}."
            )
        if len(matches) > 1:
            raise BPSAPIError(
                f"var_id {variable_id} muncul lebih dari sekali dalam katalog."
            )
        return matches[0]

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

    def _fetch_indicator_record(self, indicator, year):
        """Mengambil data berdasarkan satu record indikator yang sudah terverifikasi."""
        variable_id = indicator.get("var_id")

        if variable_id is None:
            raise BPSAPIError("Indikator katalog tidak memiliki var_id.")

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


    def fetch_indicator(self, keyword, year):
        """Alur berbasis nama indikator; dipertahankan untuk kompatibilitas."""
        indicator = self.find_indicator(keyword)
        return self._fetch_indicator_record(indicator, year)

    def fetch_indicator_from_url(self, url, year, requested_title=""):
        """URL -> identitas/slug -> title metadata -> var_id -> periode -> data."""
        indicator = self.find_indicator_from_url(
            url, requested_title=requested_title
        )
        result = self._fetch_indicator_record(indicator, year)
        result["url_info"] = indicator.get("_url_info", {})
        result["title_match_score"] = indicator.get("_title_match_score")
        return result
