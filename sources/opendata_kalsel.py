"""Adapter umum untuk dataset CSV dari portal opendata.kalselprov.go.id."""

import csv
import io
import re
import urllib.request
from threading import RLock

import requests

from config import REQUEST_HEADERS
from sources.bps_utils import parse_number_id
from sources.region_utils import normalize_region

PROVINCE_TARGET = "Prov. Kalimantan Selatan"

CSV_REQUEST_HEADERS = {
    **REQUEST_HEADERS,
    "Accept": "text/csv,*/*",
}

_CSV_CACHE = {}
_CACHE_LOCK = RLock()


def resolve_opendata_csv_url(dataset_page_url):
    match = re.search(
        r"[0-9a-fA-F]{8}-"
        r"[0-9a-fA-F]{4}-"
        r"[0-9a-fA-F]{4}-"
        r"[0-9a-fA-F]{4}-"
        r"[0-9a-fA-F]{12}",
        str(dataset_page_url or ""),
    )
    if not match:
        raise RuntimeError(
            f"Tidak bisa menemukan dataset ID dari URL Open Data Kalsel: {dataset_page_url}"
        )

    dataset_id = match.group(0)
    return (
        "https://opendata.kalselprov.go.id/api/v1/apps/"
        f"dataset/download/{dataset_id}?response_type=csv"
    )


def _download_csv_text(url, timeout=60):
    try:
        response = requests.get(
            url,
            headers=CSV_REQUEST_HEADERS,
            timeout=timeout,
        )
        if response.status_code in (403, 503):
            body_lower = (response.text or "").lower()
            if "just a moment" in body_lower or "challenges.cloudflare.com" in body_lower:
                raise RuntimeError(
                    "SOURCE_BLOCKED: opendata.kalselprov.go.id memblokir akses dengan Cloudflare."
                )
        response.raise_for_status()
        return response.content.decode("utf-8", "ignore")
    except RuntimeError:
        raise
    except Exception as error:
        print(
            f"    [OPENDATA-KALSEL] requests gagal ({error.__class__.__name__}); "
            "fallback ke urllib..."
        )

    req = urllib.request.Request(url, headers=dict(CSV_REQUEST_HEADERS))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "ignore")
        if "just a moment" in raw.lower() and "cloudflare" in raw.lower():
            raise RuntimeError(
                "SOURCE_BLOCKED: opendata.kalselprov.go.id memblokir akses dengan Cloudflare."
            )
        return raw


def _parse_value(raw):
    text = str(raw or "").strip()
    if not text or text in {"-", "—", "NA", "N/A", "null", "None"}:
        return None
    val = parse_number_id(text)
    if val is not None:
        return float(val)
    try:
        return float(text.replace(",", "."))
    except ValueError:
        return None


def _canonical_region_key(name, kd_wil=""):
    raw_name = str(name or "").strip()
    norm = normalize_region(raw_name)
    if norm in {
        "kalimantan selatan",
        "prov kalimantan selatan",
        "provinsi kalimantan selatan",
    } or str(kd_wil or "").strip() in {"63", "6300"}:
        return normalize_region(PROVINCE_TARGET)
    return norm


def _parse_opendata_csv(csv_text):
    """
    Parse CSV Open Data Kalsel menjadi {tahun: {region_norm: (label, nilai)}}.
    Mendukung 3 format:
      1. Matriks Wilayah x Tahun (header berisi kolom tahun 2016..2024, baris berisi kab/kota)
      2. Wide Tahun x Wilayah (kolom pertama tahun, header kolom lain wilayah)
      3. Long (kolom Tahun, Wilayah, dan Nilai terpisah)
    """
    sample = "\n".join(csv_text.splitlines()[:5])
    delimiter = ";" if sample.count(";") >= sample.count(",") else ","

    rows = list(csv.reader(io.StringIO(csv_text), delimiter=delimiter))
    if len(rows) < 2:
        return {}

    header = [str(col).strip().lstrip("\ufeff") for col in rows[0]]
    header_lower = [col.lower() for col in header]

    hasil = {}

    # 1. Format MATRIKS WILAYAH x TAHUN (contoh: no.;kd_wil;kabupaten/kota;satuan;2016;...;2024)
    year_cols = {
        idx: int(col)
        for idx, col in enumerate(header)
        if re.fullmatch(r"20\d{2}", col)
    }
    region_idx = next(
        (
            i for i, h in enumerate(header_lower)
            if any(k in h for k in ("kabupaten", "kota", "provinsi", "wilayah", "daerah"))
        ),
        None,
    )
    kd_wil_idx = next(
        (i for i, h in enumerate(header_lower) if h in {"kd_wil", "kode_wilayah", "kode"}),
        None,
    )

    if year_cols and region_idx is not None:
        for row in rows[1:]:
            if len(row) <= region_idx:
                continue
            reg_label = str(row[region_idx]).strip()
            if not reg_label:
                continue
            kd_wil = str(row[kd_wil_idx]).strip() if kd_wil_idx is not None and kd_wil_idx < len(row) else ""
            reg_key = _canonical_region_key(reg_label, kd_wil=kd_wil)

            for col_idx, tahun in year_cols.items():
                if col_idx >= len(row):
                    continue
                nilai = _parse_value(row[col_idx])
                if nilai is not None:
                    hasil.setdefault(tahun, {})[reg_key] = (reg_label, nilai)
        return hasil

    # 2. Format WIDE TAHUN x WILAYAH (contoh: Tahun;Kab. Tanah Laut;...)
    is_wide = any(
        re.fullmatch(r"20\d{2}", str(row[0]).strip())
        for row in rows[1:6]
        if row
    )
    if is_wide:
        for row in rows[1:]:
            if not row:
                continue
            tahun_text = str(row[0]).strip()
            if not re.fullmatch(r"20\d{2}", tahun_text):
                continue
            tahun = int(tahun_text)
            per_wilayah = hasil.setdefault(tahun, {})
            for idx in range(1, len(header)):
                if idx >= len(row):
                    continue
                nilai = _parse_value(row[idx])
                if nilai is not None:
                    reg_label = header[idx]
                    reg_key = _canonical_region_key(reg_label)
                    per_wilayah[reg_key] = (reg_label, nilai)
        return hasil

    # 3. Format LONG (kolom Tahun, Wilayah, dan Nilai terpisah)
    year_idx = next(
        (i for i, h in enumerate(header_lower) if "tahun" in h or "year" in h),
        None,
    )
    val_idx = next(
        (
            i for i, h in enumerate(header_lower)
            if any(k in h for k in ("iklh", "indeks", "nilai", "jumlah", "capaian", "persentase", "value"))
            and i not in (year_idx, region_idx)
        ),
        None,
    )
    if val_idx is None and len(header) >= 2:
        val_idx = len(header) - 1

    if year_idx is None or val_idx is None:
        return {}

    for row in rows[1:]:
        if len(row) <= max(year_idx, val_idx):
            continue
        tahun_match = re.search(r"\b(20\d{2})\b", str(row[year_idx]))
        if not tahun_match:
            continue
        tahun = int(tahun_match.group(1))
        nilai = _parse_value(row[val_idx])
        if nilai is None:
            continue

        reg_label = (
            str(row[region_idx]).strip()
            if region_idx is not None and region_idx < len(row)
            else PROVINCE_TARGET
        )
        reg_key = _canonical_region_key(reg_label)
        hasil.setdefault(tahun, {})[reg_key] = (reg_label or PROVINCE_TARGET, nilai)

    return hasil


def _get_dataset_data(dataset_page_url):
    cache_key = str(dataset_page_url or "").strip()
    with _CACHE_LOCK:
        if cache_key in _CSV_CACHE:
            return _CSV_CACHE[cache_key]

        csv_url = resolve_opendata_csv_url(cache_key)
        print(f"    [OPENDATA-KALSEL] Mengunduh CSV: {csv_url}")
        csv_text = _download_csv_text(csv_url, timeout=60)
        data = _parse_opendata_csv(csv_text)
        print(f"    [OPENDATA-KALSEL] Tahun tersedia: {sorted(data.keys())}")
        _CSV_CACHE[cache_key] = data
        return data


def scrape_opendata_kalsel(url, tahun, description=None, wilayah=None, instruction=None):
    year = int(tahun)
    all_data = _get_dataset_data(url)

    if not all_data:
        raise RuntimeError(
            "CSV Open Data Kalsel kosong atau struktur kolom tidak dikenali."
        )

    year_data = all_data.get(year)
    if not year_data:
        raise RuntimeError(
            f"Data tahun {year} tidak tersedia pada Open Data Kalsel. "
            f"Tahun tersedia: {sorted(all_data.keys())}."
        )

    targets = list(getattr(instruction, "target_wilayahs", []) or [])
    if not targets:
        targets = [str(wilayah or PROVINCE_TARGET).strip()]

    values = {}
    for target in targets:
        t_key = _canonical_region_key(target)
        if t_key in year_data:
            _, nilai = year_data[t_key]
            values[target] = nilai

    if not values:
        available_regions = [label for label, _ in year_data.values()]
        raise RuntimeError(
            f"Wilayah target {targets} tidak ditemukan untuk tahun {year}. "
            f"Wilayah tersedia: {available_regions}."
        )

    if len(values) == 1:
        return next(iter(values.values()))

    return values


__all__ = ["scrape_opendata_kalsel"]