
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


def _dimension_key(parts):
    """Return API key candidates for both delimited and compact BPS keys."""
    return (" ".join(str(x) for x in parts), "".join(str(x) for x in parts))


def _label_match(label, requested_text):
    label_key = normalize_region_key(label)
    request_key = normalize_region_key(requested_text)
    if not label_key or not request_key:
        return False
    return label_key in request_key or request_key in label_key


def normalize_dynamic_data(
    payload,
    target_regions=None,
    target_unit=None,
    target_text=None,
):
    """Normalize BPS Dynamic Table data, including category/annual dimensions.

    ``target_text`` is optional. When supplied, it selects a unique category
    (turvar) and, where available, the published annual ``Jumlah``/``Total``
    value (turtahun). Missing aggregates remain explicit ``None`` records;
    quarterly values are never substituted.
    """
    if not isinstance(payload, dict):
        raise BPSNormalizationError("Payload BPS harus berupa dictionary.")
    if payload.get("status") != "OK":
        raise BPSNormalizationError("Status respons API BPS bukan OK.")
    if payload.get("data-availability") != "available":
        raise BPSNormalizationError("Data indikator tidak tersedia.")

    datacontent = payload.get("datacontent")
    if not isinstance(datacontent, dict) or not datacontent:
        raise BPSNormalizationError("datacontent kosong atau tidak valid.")

    variables = payload.get("var") or []
    periods = payload.get("tahun") or []
    regions = payload.get("vervar") or []
    if not variables or not periods:
        raise BPSNormalizationError("Metadata indikator atau periode tidak tersedia.")

    variable = variables[0]
    period = periods[0]
    indicator_name = variable.get("label", "")
    source_unit = variable.get("unit") or ""
    year = str(period.get("label", ""))

    source_unit_key = normalize_unit_key(source_unit)
    output_unit = source_unit
    if target_unit == "Juta Rupiah/Orang/Tahun" and source_unit_key == "ribu rupiah/orang/tahun":
        output_unit = target_unit

    target_map = None
    if target_regions:
        target_map = {
            normalize_region_key(clean_region_name(name)): clean_region_name(name)
            for name in target_regions
        }

    # In BPS Dynamic Table, vervar is geographic; turvar is the category.
    category_mode = bool(target_text) and bool(payload.get("turvar")) and bool(payload.get("turtahun"))
    if category_mode:
        category_items = payload.get("turvar") or []
        selected_categories = [item for item in category_items if _label_match(item.get("label", ""), target_text)]
        if len(selected_categories) != 1:
            raise BPSNormalizationError("Kategori yang diminta tidak ditemukan secara unik pada metadata BPS.")
        annual_items = [item for item in (payload.get("turtahun") or []) if normalize_unit_key(item.get("label")) in {"jumlah", "total"}]
        if len(annual_items) != 1:
            raise BPSNormalizationError("Dimensi agregat tahunan Jumlah/Total tidak ditemukan secara unik.")
        region_map = {str(item.get("val")): clean_region_name(item.get("label")) for item in regions if item.get("val") is not None}
        selected_regions = []
        for code, label in region_map.items():
            normalized = normalize_region_key(label)
            if target_map is None or normalized in target_map:
                selected_regions.append((code, label, target_map.get(normalized, label) if target_map else label))
        if not selected_regions:
            raise BPSNormalizationError("Wilayah yang diminta tidak ditemukan pada metadata BPS.")
        category, annual = selected_categories[0], annual_items[0]
        records = []
        for region_code, source_region, output_region in selected_regions:
            parts = [region_code, variable.get("val"), category.get("val"), period.get("val"), annual.get("val")]
            value = next((datacontent[k] for k in _dimension_key(parts) if k in datacontent), None)
            try:
                numeric_value = None if value is None or isinstance(value, bool) else float(str(value).replace(",", "."))
            except (TypeError, ValueError):
                numeric_value = None
            if numeric_value is not None and output_unit == "Juta Rupiah/Orang/Tahun" and source_unit_key == "ribu rupiah/orang/tahun":
                numeric_value /= 1000
            records.append({"indicator": indicator_name, "unit": output_unit, "source_unit": source_unit, "period": year, "period_val": str(period.get("val", "")), "region_code": region_code, "region": output_region, "source_region": source_region, "category": clean_region_name(category.get("label", "")), "aggregate": clean_region_name(annual.get("label", "")), "value": numeric_value, "status": "available" if numeric_value is not None else "not_available", "source": "BPS_API"})
        return records

    region_map = {
        str(item.get("val")): clean_region_name(item.get("label"))
        for item in regions if item.get("val") is not None
    }
    records = []
    for key, value in datacontent.items():
        if not isinstance(key, str) or not key.isdigit() or len(key) < 4:
            continue
        region_code = key[:4]
        source_region_name = region_map.get(region_code)
        if not source_region_name:
            continue
        normalized_region = normalize_region_key(source_region_name)
        if target_map is not None and normalized_region not in target_map:
            continue
        output_region_name = target_map[normalized_region] if target_map is not None else source_region_name
        if value is None:
            numeric_value = None
        else:
            try:
                numeric_value = float(str(value).replace(",", "."))
            except (ValueError, TypeError):
                continue
        if numeric_value is not None and output_unit == "Juta Rupiah/Orang/Tahun" and source_unit_key == "ribu rupiah/orang/tahun":
            numeric_value /= 1000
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
        raise BPSNormalizationError("Tidak ditemukan data wilayah yang valid.")
    return records

def normalize_category_annual_data(
    payload, requested_metric, target_regions=None,
    province_name='Prov. Kalimantan Selatan',
):
    """Read one category's *published annual* figure from a provincial table.

    Only applicable to tables whose ``vervar`` dimension is "Lapangan Usaha".
    In such tables ``vervar`` codes are NOT geographical codes.
    """
    if not isinstance(payload, dict) or payload.get('status') != 'OK' or payload.get('data-availability') != 'available':
        raise BPSNormalizationError('Respons API BPS tidak tersedia atau tidak valid.')
    if 'lapangan usaha' not in normalize_unit_key(payload.get('labelvervar')):
        raise BPSNormalizationError('Dimensi vervar bukan Lapangan Usaha.')

    if target_regions:
        requested_province = normalize_region_key(province_name)
        matches = [x for x in target_regions if normalize_region_key(x) == requested_province]
        if not matches:
            raise BPSNormalizationError('Sumber provinsi tidak memuat wilayah kabupaten/kota yang diminta.')
        region_name = matches[0]
    else:
        region_name = province_name

    # Resolve a category from the requested metric and actual BPS labels.
    request = ' '.join(re.findall(r'[a-z0-9]+', str(requested_metric).casefold()))
    candidates = []
    for category in payload.get('vervar') or []:
        label = re.sub(r'^\s*[A-Z](?:,[A-Z])*\.\s*', '', str(category.get('label') or ''))
        normalized_label = ' '.join(re.findall(r'[a-z0-9]+', label.casefold()))
        if normalized_label and normalized_label in request:
            candidates.append(category)

    # Jika tidak menyebut sub-sektor spesifik tetapi meminta total PDRB, ambil baris agregat PDRB.
    if not candidates and re.search(r'\b(?:pdrb|produk domestik regional bruto)\b', request):
        for category in payload.get('vervar') or []:
            label = re.sub(r'^\s*[A-Z](?:,[A-Z])*\.\s*', '', str(category.get('label') or ''))
            normalized_label = ' '.join(re.findall(r'[a-z0-9]+', label.casefold()))
            if normalized_label in {'produk domestik regional bruto', 'pdrb', 'jumlah', 'total'}:
                candidates.append(category)

    if len(candidates) != 1:
        raise BPSNormalizationError('Kategori lapangan usaha tidak ditemukan secara unik dalam nama indikator.')

    turtahun_items = payload.get('turtahun') or []
    annual_periods = [x for x in turtahun_items if normalize_unit_key(x.get('label')) in ('jumlah', 'total')]
    if not annual_periods and len(turtahun_items) == 1:
        single_label = normalize_unit_key(turtahun_items[0].get('label'))
        if not re.search(
            r'\b(?:triwulan|kuartal|semester|januari|februari|maret|april|mei|juni|juli|agustus|september|oktober|november|desember)\b',
            single_label,
        ):
            annual_periods = turtahun_items
    if len(annual_periods) != 1:
        raise BPSNormalizationError('Periode tahunan Jumlah/Total tidak dapat ditentukan secara unik.')
    variable = payload.get('var') or []
    subvariables = payload.get('turvar') or []
    years = payload.get('tahun') or []
    if len(variable) != 1 or len(years) != 1 or not subvariables:
        raise BPSNormalizationError('Dimensi variabel/tahun tidak tunggal; diperlukan pemilihan eksplisit.')

    if len(subvariables) == 1:
        selected_subvar = subvariables[0]
    else:
        subvar_matches = []
        wants_adhb = bool(re.search(r'\badhb\b|atas dasar harga berlaku', request))
        wants_adhk = bool(re.search(r'\badhk\b|atas dasar harga konstan', request))
        for item in subvariables:
            sub_norm = ' '.join(re.findall(r'[a-z0-9]+', str(item.get('label') or '').casefold()))
            if not sub_norm:
                continue
            if sub_norm in request:
                subvar_matches.append(item)
            elif wants_adhb and 'harga berlaku' in sub_norm:
                subvar_matches.append(item)
            elif wants_adhk and 'harga konstan' in sub_norm:
                subvar_matches.append(item)
        if len(subvar_matches) != 1:
            raise BPSNormalizationError('Dimensi turunan variabel (turvar) tidak dapat ditentukan secara unik.')
        selected_subvar = subvar_matches[0]

    parts = (
        candidates[0]['val'], variable[0]['val'], selected_subvar['val'],
        years[0]['val'], annual_periods[0]['val'],
    )
    datacontent = payload.get('datacontent') or {}
    value = next((datacontent[k] for k in _dimension_key(parts) if k in datacontent), None)
    try:
        if value is None or isinstance(value, bool):
            raise ValueError('Missing annual value')
        numeric_value = float(str(value).replace(',', '.'))
    except (ValueError, TypeError) as exc:
        raise BPSNormalizationError('Nilai tahunan kategori yang dipilih tidak tersedia; tidak menggunakan triwulan sebagai pengganti.') from exc

    return [{
        'indicator': variable[0].get('label', ''),
        'unit': variable[0].get('unit', ''),
        'source_unit': variable[0].get('unit', ''),
        'period': str(years[0].get('label', '')),
        'period_val': str(years[0].get('val', '')),
        'region_code': '',
        'region': region_name,
        'source_region': province_name,
        'category': candidates[0].get('label', ''),
        'annual_period': annual_periods[0].get('label', ''),
        'value': numeric_value,
        'source': 'BPS_API',
    }]
