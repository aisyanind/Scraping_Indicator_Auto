"""Adapter data APBD (Pajak Daerah, PAD, dll.) dari portal DJPK Kemenkeu."""

import threading
import xml.etree.ElementTree as ET

import requests
import urllib3

from config import REQUEST_HEADERS
from sources.bps_utils import parse_number_id
from sources.region_utils import normalize_region

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

DJPK_CSV_URL = "https://djpk.kemenkeu.go.id/portal/csv_apbd"
PROVINCE_TARGET = "Prov. Kalimantan Selatan"
PROVINSI_KALSEL_CODE = "16"

# Kode pemda Kemendagri/DJPK untuk Provinsi Kalimantan Selatan (provinsi=16)
# "--" = Semua pemda (konsolidasi Pemprov + 13 Kab/Kota se-Kalsel),
# "00" = Pemerintah Provinsi Kalimantan Selatan saja.
KALSEL_PEMDA_CODES = {
    normalize_region("Prov. Kalimantan Selatan"): "--",
    normalize_region("Kalimantan Selatan"): "--",
    normalize_region("Pemprov Kalimantan Selatan"): "00",
    normalize_region("Kab. Tanah Laut"): "01",
    normalize_region("Kab. Kotabaru"): "02",
    normalize_region("Kab. Banjar"): "03",
    normalize_region("Kab. Barito Kuala"): "04",
    normalize_region("Kab. Tapin"): "05",
    normalize_region("Kab. Hulu Sungai Selatan"): "06",
    normalize_region("Kab. Hulu Sungai Tengah"): "07",
    normalize_region("Kab. Hulu Sungai Utara"): "08",
    normalize_region("Kab. Tabalong"): "09",
    normalize_region("Kab. Tanah Bumbu"): "10",
    normalize_region("Kab. Balangan"): "11",
    normalize_region("Kota Banjarmasin"): "12",
    normalize_region("Kota Banjarbaru"): "13",
}

_DJPK_CACHE = {}
_CACHE_LOCK = threading.Lock()


def _parse_djpk_xml(xml_text):
    """Parse SpreadsheetML XML dari /portal/csv_apbd menjadi dict {akun_lower: row_dict}."""
    root = ET.fromstring(xml_text)
    rows = []
    for elem in root.iter():
        if elem.tag.endswith("Row"):
            cells = []
            for cell in elem:
                if cell.tag.endswith("Cell"):
                    val_text = ""
                    for data in cell:
                        if data.tag.endswith("Data") and data.text is not None:
                            val_text = data.text.strip()
                            break
                    cells.append(val_text)
            if cells:
                rows.append(cells)

    if len(rows) < 2:
        return {}

    parsed = {}
    for row in rows[1:]:
        akun = str(row[0] or "").strip()
        if not akun:
            continue
        anggaran = parse_number_id(row[1]) if len(row) > 1 else None
        realisasi = parse_number_id(row[2]) if len(row) > 2 else None
        persentase = parse_number_id(row[3]) if len(row) > 3 else None

        # Fallback float standar jika angka XML memakai titik desimal tanpa pemisah ribuan
        if anggaran is None and len(row) > 1:
            try:
                anggaran = float(row[1])
            except ValueError:
                pass
        if realisasi is None and len(row) > 2:
            try:
                realisasi = float(row[2])
            except ValueError:
                pass

        parsed[akun.lower()] = {
            "akun": akun,
            "anggaran": anggaran,
            "realisasi": realisasi,
            "persentase": persentase,
        }

    return parsed


def _fetch_apbd_table(tahun, pemda_code):
    cache_key = (int(tahun), str(pemda_code))
    with _CACHE_LOCK:
        if cache_key in _DJPK_CACHE:
            return _DJPK_CACHE[cache_key]

    params = {
        "type": "apbd",
        "periode": "12",
        "tahun": str(int(tahun)),
        "provinsi": PROVINSI_KALSEL_CODE,
        "pemda": str(pemda_code),
    }
    headers = {
        **REQUEST_HEADERS,
        "Referer": "https://djpk.kemenkeu.go.id/portal/data/apbd",
    }

    resp = requests.get(
        DJPK_CSV_URL,
        params=params,
        headers=headers,
        timeout=30,
        verify=False,
    )
    resp.raise_for_status()

    text = resp.content.decode("utf-8", errors="ignore").strip()
    if not text.startswith("<?xml") and "<Workbook" not in text:
        raise RuntimeError(
            f"SOURCE_UNAVAILABLE: DJPK tidak mengembalikan data XML APBD untuk tahun {tahun}."
        )

    table = _parse_djpk_xml(text)
    with _CACHE_LOCK:
        _DJPK_CACHE[cache_key] = table
    return table


def _detect_target_akun(description):
    lower = str(description or "").lower()
    if "retribusi daerah" in lower:
        return "retribusi daerah"
    if "pendapatan asli daerah" in lower or re_pad(lower):
        return "pad"
    if "pendapatan daerah" in lower:
        return "pendapatan daerah"
    return "pajak daerah"


def re_pad(text):
    import re
    return bool(re.search(r"\bpad\b", text))


def scrape_djpk_apbd(url, tahun, description=None, wilayah=None, instruction=None):
    """
    Ambil Realisasi (atau Anggaran) akun APBD dari DJPK Kemenkeu.
    Nilai dikonversi dari Rupiah penuh ke MILIAR RUPIAH agar selaras dengan PDRB BPS.
    """
    year = int(tahun)
    akun_key = _detect_target_akun(description)
    lower_desc = str(description or "").lower()
    use_anggaran = "anggaran" in lower_desc and "realisasi" not in lower_desc
    field_key = "anggaran" if use_anggaran else "realisasi"

    targets = list(getattr(instruction, "target_wilayahs", []) or [])
    if not targets:
        targets = [str(wilayah or PROVINCE_TARGET).strip()]

    values = {}
    for target in targets:
        pemda_code = KALSEL_PEMDA_CODES.get(normalize_region(target))
        if not pemda_code:
            continue

        table = _fetch_apbd_table(year, pemda_code)
        row = table.get(akun_key)
        if not row:
            continue

        raw_val = row.get(field_key)
        if raw_val is None or float(raw_val) <= 0:
            continue

        # Konversi Rupiah penuh -> Miliar Rupiah
        values[target] = round(float(raw_val) / 1_000_000_000, 6)

    if not values:
        raise RuntimeError(
            f"SOURCE_UNAVAILABLE: Data {field_key} '{akun_key}' tahun {year} "
            "belum tersedia atau bernilai 0 pada portal DJPK."
        )

    print(
        f"    [DJPK-APBD] Tahun {year} ({akun_key} - {field_key}): "
        f"{values} (Miliar Rupiah)"
    )

    if len(values) == 1:
        return next(iter(values.values()))

    return values


__all__ = ["scrape_djpk_apbd"]