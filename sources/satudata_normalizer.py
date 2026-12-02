"""Normalisasi respons tabel Satu Data KLH untuk format ExtractionResult."""
import re
from sources.region_utils import normalize_region
from sources.bps_utils import parse_number_id


def _norm_key(value):
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).strip()


def _number(value):
    if value is None or str(value).strip() in {"", "-", "—", "NA", "N/A"}:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return parse_number_id(str(value).strip())


def _find_column(columns, candidates):
    normalized = {col: _norm_key(col) for col in columns}
    for candidate in candidates:
        c = _norm_key(candidate)
        for original, key in normalized.items():
            if key == c or c in key:
                return original
    return None


def normalize_iklh_rows(rows, year, level, target_regions=None):
    """Ubah baris API menjadi {nama_wilayah: nilai} untuk tahun dan level."""
    if not isinstance(rows, list) or not rows:
        raise ValueError("Respons tabel Satu Data kosong atau bukan daftar baris.")
    if not all(isinstance(row, dict) for row in rows):
        raise ValueError("Format baris tabel Satu Data tidak dikenali.")

    columns = list(rows[0].keys())
    year_col = _find_column(columns, [f"IKLH {year}", str(year)])
    if not year_col:
        # Beberapa tabel menyajikan nilai di kolom IKLH tanpa tahun.
        year_col = _find_column(columns, ["IKLH", "Nilai IKLH", "Indeks Kualitas Lingkungan Hidup"])
    if not year_col:
        raise ValueError(f"Kolom nilai IKLH tahun {year} tidak ditemukan. Kolom: {columns}")

    if level == "provinsi":
        region_col = _find_column(columns, ["Provinsi"])
        province_col = None
    else:
        region_col = _find_column(columns, ["Kabupaten/Kota", "Kabupaten Kota", "Kab/Kota", "Nama Kabupaten/Kota"])
        province_col = _find_column(columns, ["Provinsi"])

    if not region_col:
        raise ValueError(f"Kolom wilayah untuk level {level} tidak ditemukan. Kolom: {columns}")

    targets = {normalize_region(x): str(x) for x in (target_regions or []) if str(x).strip()}
    result = {}
    for row in rows:
        if province_col:
            province = str(row.get(province_col) or "").strip()
            if province and normalize_region(province) not in {
                normalize_region("Kalimantan Selatan"),
                normalize_region("Prov. Kalimantan Selatan"),
            }:
                continue
        source_name = str(row.get(region_col) or "").strip()
        if not source_name or source_name.upper() in {"NASIONAL", "INDONESIA"}:
            continue
        if level == "provinsi" and normalize_region(source_name) != normalize_region("Kalimantan Selatan"):
            continue
        if level == "provinsi":
            canonical = "Prov. Kalimantan Selatan"
        elif source_name.casefold().startswith("kabupaten "):
            canonical = "Kab. " + source_name[len("Kabupaten "):]
        elif source_name.casefold().startswith("kota "):
            canonical = "Kota " + source_name[len("Kota "):]
        else:
            canonical = source_name
        if targets and normalize_region(canonical) not in targets:
            continue
        value = _number(row.get(year_col))
        if value is not None:
            result[canonical] = value

    if not result:
        raise ValueError(f"Tidak ditemukan nilai IKLH tahun {year} untuk target wilayah.")
    return result
