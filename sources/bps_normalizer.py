
import re
from html import unescape


class BPSNormalizationError(ValueError):
    """Kesalahan ketika menormalisasi respons Dynamic Table BPS."""


def clean_region_name(value):
    """Membersihkan label wilayah dari HTML dan format BPS."""

    value = unescape(str(value or ""))
    value = re.sub(r"<[^>]+>", " ", value)
    value = re.sub(r"\s+", " ", value)

    return value.strip()


def normalize_region_key(value):
    """Menyeragamkan nama wilayah untuk keperluan pencocokan."""

    value = clean_region_name(value).casefold()

    prefixes = [
        r"^provinsi\s+",
        r"^prov\.?\s*",
        r"^kabupaten\s+",
        r"^kab\.?\s*",
        r"^kota\s+",
    ]

    for prefix in prefixes:
        value = re.sub(prefix, "", value)

    value = " ".join(value.split())

    aliases = {
        "banjarbaru": "banjar baru",
        "banjar baru": "banjar baru",
    }

    return aliases.get(value, value)


def normalize_unit_key(value):
    """Menyeragamkan penulisan satuan."""

    value = unescape(str(value or "")).casefold()
    value = re.sub(r"\s+", " ", value)

    return value.strip()


def normalize_dynamic_data(
    payload,
    target_regions=None,
    target_unit=None,
):
    """
    Mengubah respons Dynamic Table BPS menjadi daftar record.

    Parameters:
        payload:
            Respons Dynamic Table BPS.

        target_regions:
            None = semua wilayah.
            List = hanya wilayah yang diminta.
            Nama wilayah hasil mengikuti format input.

        target_unit:
            None = menggunakan satuan asli API.
            "Juta Rupiah/Orang/Tahun" =
            mengonversi ribu rupiah menjadi juta rupiah.

    Returns:
        list[dict]
    """

    if not isinstance(payload, dict):
        raise BPSNormalizationError(
            "Payload BPS harus berupa dictionary."
        )

    if payload.get("status") != "OK":
        raise BPSNormalizationError(
            "Status respons API BPS bukan OK."
        )

    if payload.get("data-availability") != "available":
        raise BPSNormalizationError(
            "Data indikator tidak tersedia."
        )

    datacontent = payload.get("datacontent")

    if not isinstance(datacontent, dict) or not datacontent:
        raise BPSNormalizationError(
            "datacontent kosong atau tidak valid."
        )

    variables = payload.get("var") or []
    periods = payload.get("tahun") or []
    regions = payload.get("vervar") or []

    if not variables or not periods:
        raise BPSNormalizationError(
            "Metadata indikator atau periode tidak tersedia."
        )

    variable = variables[0]
    period = periods[0]

    indicator_name = variable.get("label", "")
    source_unit = variable.get("unit") or ""
    year = str(period.get("label", ""))

    # Pemetaan kode wilayah dari metadata BPS.
    region_map = {
        str(item.get("val")): clean_region_name(
            item.get("label")
        )
        for item in regions
        if item.get("val") is not None
    }

    # Pemetaan nama wilayah standar dari Apps Script.
    target_map = None

    if target_regions:
        target_map = {}

        for item in target_regions:
            original_name = clean_region_name(item)
            normalized_name = normalize_region_key(original_name)

            if normalized_name:
                target_map[normalized_name] = original_name

    # Penentuan satuan hasil.
    output_unit = source_unit
    source_unit_key = normalize_unit_key(source_unit)

    if (
        target_unit == "Juta Rupiah/Orang/Tahun"
        and source_unit_key == "ribu rupiah/orang/tahun"
    ):
        output_unit = target_unit

    records = []

    for key, value in datacontent.items():

        if not isinstance(key, str) or not key.isdigit():
            continue

        # Empat digit pertama merupakan kode wilayah.
        if len(key) < 4:
            continue

        region_code = key[:4]

        # Nama wilayah asli dari API BPS.
        source_region_name = region_map.get(region_code)

        if not source_region_name:
            continue

        # Cocokkan nama wilayah.
        if target_map is not None:

            normalized_region = normalize_region_key(
                source_region_name
            )

            if normalized_region not in target_map:
                continue

            output_region_name = target_map[normalized_region]

        else:
            output_region_name = source_region_name

        if value is None:
            continue

        try:
            numeric_value = float(value)
        except (ValueError, TypeError):
            continue

        # Konversi satuan jika diperlukan.
        if output_unit == "Juta Rupiah/Orang/Tahun":
            if source_unit_key == "ribu rupiah/orang/tahun":
                numeric_value /= 1000

        # Simpan hasil normalisasi.
        records.append({
            "indicator": indicator_name,
            "unit": output_unit,
            "source_unit": source_unit,
            "period": year,
            "period_val": str(period.get("val", "")),
            "region_code": region_code,
            "region": output_region_name,
            "source_region": source_region_name,
            "value": numeric_value,
            "source": "BPS_API",
        })

    if not records:
        raise BPSNormalizationError(
            "Tidak ditemukan data wilayah yang valid."
        )

    return records
