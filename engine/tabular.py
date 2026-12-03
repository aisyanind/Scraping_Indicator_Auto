import re
from io import StringIO
from typing import Iterable

import pandas as pd

from models import ExtractionResult
from engine.instructions import Instruction
from sources.bps_utils import METRIC_SYNONYMS
from sources.region_utils import (
    normalize_region, normalize_text, REGION_ALIASES, regions_match,
)


REGION_HINTS = {
    "wilayah", "provinsi", "province", "kabupaten", "kab", "kota",
    "kab/kota", "kabupaten/kota", "daerah", "dati1", "dati2",
}
YEAR_HINTS = {"tahun", "year", "periode", "period"}
_EUROPEAN_NUMBER_RE = re.compile(
    r"(?<!\d)\d{1,3}(?:\.\d{3})+,\d+(?!\d)"
)
_US_NUMBER_RE = re.compile(
    r"(?<!\d)\d{1,3}(?:,\d{3})+\.\d+(?!\d)"
)

# Term metric yang terlalu umum muncul di halaman mana pun (judul dokumen,
# narasi pembuka). Kehadiran saja di context TIDAK cukup bukti bahwa tabel
# memang membahas indikator yang diminta.
GENERIC_METRIC_TERMS = {
    "jumlah", "total", "semua", "seluruh", "tahun", "angka", "nilai",
    "data", "persentase", "proporsi", "rasio", "rata", "maks", "min",
    "awal", "akhir",
}

UNIT_NOISE_TERMS = {
    "per", "kelahiran", "hidup", "penduduk", "jiwa", "kasus", "orang",
    "hari", "bulan", "persen", "indeks", "1000", "10000", "100000",
    "10.000", "100.000", "1.000",
}

BUILTIN_INDICATOR_ALIASES = {
    "angka kematian ibu": ["aki", "kematian ibu", "maternal mortality"],
    "angka kematian bayi": ["akb", "kematian bayi", "infant mortality"],
    "tuberkulosis": ["tbc", "tb", "tb paru"],
}


def _clean_metric_terms(terms: list[str]) -> list[str]:
    cleaned = []
    for t in terms or []:
        norm = normalize_text(t)
        if not norm or norm in UNIT_NOISE_TERMS:
            continue
        if re.fullmatch(r"[\d.,]+", norm):
            continue
        if norm not in cleaned:
            cleaned.append(norm)
    return cleaned


def _expand_aliases(terms: list[str]) -> list[str]:
    expanded = list(terms)
    joined = " ".join(terms)
    for phrase, aliases in BUILTIN_INDICATOR_ALIASES.items():
        if phrase in joined:
            for alias in aliases:
                if alias not in expanded:
                    expanded.append(alias)
    return expanded


def _specific_metric_terms(terms):
    """Term metric yang bersifat khas indikator (bukan kata generik/angka)."""
    specific = []
    for term in terms or []:
        norm = normalize_text(term)
        if not norm or norm in GENERIC_METRIC_TERMS or norm in UNIT_NOISE_TERMS:
            continue
        if re.fullmatch(r"[\d.,]+", norm):
            continue
        if norm not in specific:
            specific.append(norm)
    return specific


def read_html_dataframes(html, decimal=None, thousands=None):
    """Read HTML tables while preserving the number format used in the page."""
    text = str(html or "")
    options = {}

    if decimal is not None or thousands is not None:
        if decimal is not None:
            options["decimal"] = decimal
        if thousands is not None:
            options["thousands"] = thousands
    else:
        european_numbers = len(_EUROPEAN_NUMBER_RE.findall(text))
        us_numbers = len(_US_NUMBER_RE.findall(text))
        if european_numbers > us_numbers and european_numbers:
            options.update(decimal=",", thousands=".")
        elif us_numbers:
            options.update(decimal=".", thousands=",")

    return pd.read_html(StringIO(text), **options)


def _frame_metric_relevant(context: str, columns, terms) -> bool:
    """
    Guard anti-sukses-salah: frame hanya layak dipertimbangkan bila ada
    minimal satu term metric KHAS indikator yang match di context halaman
    atau nama kolom. Frame tanpa context (CSV/Excel tanpa attrs) lolos
    tanpa penilaian — pengetatan hanya untuk sumber yang membawa context.

    Contoh yang ditolak: tabel "Jumlah rumah sakit" saat indikator
    "Jumlah kasus Tuberkulosis" (context hanya memuat 'jumlah' + tahun).
    """
    specific = _specific_metric_terms(terms)
    if not specific or not str(context or "").strip():
        return True

    haystack = " ".join(
        [str(context or ""), *(str(col) for col in columns)]
    )
    haystack = normalize_text(haystack)
    if not haystack:
        return True

    for norm_term in _expand_aliases(specific):
        candidates = [norm_term] + [
            normalize_text(syn)
            for syn in METRIC_SYNONYMS.get(norm_term, [])
        ]
        if any(candidate and candidate in haystack for candidate in candidates):
            return True
    return False


def _flatten_columns(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    cols = []
    seen = {}
    for col in df.columns:
        if isinstance(col, tuple):
            text = " ".join(
                str(x) for x in col if str(x).lower() != "nan"
            )
        else:
            text = str(col)
        normalized = normalize_text(text)

        # Hindari nama kolom duplikat (df[col] jadi DataFrame).
        if normalized in seen:
            seen[normalized] += 1
            normalized = f"{normalized}__{seen[normalized]}"
        else:
            seen[normalized] = 1

        cols.append(normalized)
    df.columns = cols
    return df


def _find_columns(df: pd.DataFrame, hints: set[str]) -> list[str]:
    matches = []
    for col in df.columns:
        c = normalize_text(col)
        if any(hint in c for hint in hints):
            matches.append(col)
    return matches


def _cell_matches_target_region(value, targets) -> bool:
    """True hanya untuk label sel yang sama dengan salah satu target wilayah."""
    text = str(value or "").strip()
    if not text or text.lower() in {"nan", "none", "-"}:
        return False
    return any(regions_match(text, target) for target in targets)


def _find_region_columns(
    df: pd.DataFrame,
    instruction: "Instruction",
) -> list[str]:
    """Deteksi kolom label wilayah tanpa menganggap judul metrik sebagai wilayah.

    Header generik seperti ``Kabupaten/Kota + Provinsi`` baru dianggap
    kolom wilayah jika isi kolomnya benar-benar memuat label target. Header
    wide yang merupakan nama wilayah harus cocok secara identik setelah
    normalisasi; pencocokan substring sengaja dihindari.
    """
    targets = instruction.target_wilayahs or []
    cols = []

    for col in df.columns:
        header = normalize_text(col)
        header_is_region = any(
            regions_match(col, target) for target in targets
        )
        if header_is_region:
            cols.append(col)
            continue

        header_has_region_hint = any(
            hint in header for hint in REGION_HINTS
        )
        if not header_has_region_hint:
            continue

        # Header generik saja belum cukup. Isi kolom harus berisi label
        # wilayah yang cocok dengan target, bukan angka/nilai indikator.
        values = df[col].dropna().astype(str).map(str.strip)
        matched = values.map(
            lambda value: _cell_matches_target_region(value, targets)
        )
        if matched.any():
            cols.append(col)

    return cols


def _extract_year_from_column(col_name):
    text = normalize_text(col_name)
    m = re.search(r"\b(20\d{2})\b", text)
    if m:
        return int(m.group(1))
    return None


def _metric_score(
    column: str,
    terms: list[str],
    context: str = "",
    raw_instruction: str = "",
) -> float:
    c = normalize_text(column)
    raw = normalize_text(raw_instruction)

    if not c or re.fullmatch(r"_+\d*", c):
        return 0.0

    # Definisi khusus indikator SIPSN 42.c.1 yang telah diverifikasi:
    # "Timbulan Sampah Terolah di Fasilitas Pengolahan Sampah (%)"
    # menggunakan kolom "% Sampah Terkelola (B+C)/A", bukan
    # "% Penanganan Sampah (C/A)".
    is_sipsn_managed_waste = (
        "timbulan sampah terolah" in raw
        and "fasilitas pengolahan sampah" in raw
    )
    if is_sipsn_managed_waste:
        if "sampah terkelola" in c and "b+c" in c:
            return 2.0
        if "penanganan sampah" in c or "recycling rate" in c:
            return -1.0

    effective_terms = _expand_aliases(_clean_metric_terms(terms))
    if not effective_terms:
        return 0.25

    def score_text(text):
        hits = 0.0
        for term in effective_terms:
            if re.search(rf"(?<!\w){re.escape(term)}(?!\w)", text):
                hits += 1.0
                continue
            synonyms = METRIC_SYNONYMS.get(term, [])
            if any(
                re.search(rf"(?<!\w){re.escape(normalize_text(syn))}(?!\w)", text)
                for syn in synonyms
            ):
                hits += 0.8
        return min(1.0, hits / max(len(effective_terms), 1))

    column_score = score_text(c)
    context_score = score_text(normalize_text(context))

    is_year_col = bool(re.fullmatch(r"20\d{2}", c))
    if column_score == 0.0 and not is_year_col:
        return context_score * 0.35

    return max(column_score, context_score * 0.90)


def _unit_score(column: str, instruction: "Instruction") -> float:
    """Prefer columns whose displayed unit matches the requested measure."""
    raw_instruction = str(instruction.raw or "").lower()
    normalized_column = normalize_text(column)

    wants_percent = bool(
        re.search(
            r"%|\bpercent(?:age)?\b|\bpersen(?:tase)?\b",
            raw_instruction,
        )
    )
    if not wants_percent:
        return 0.0

    if re.search(r"%|\bpercent(?:age)?\b|\bpersen(?:tase)?\b", normalized_column):
        return 1.0

    if re.search(
        r"\b(?:ton|tonne|kg|kilogram|gram|liter|litre|m3|m³)\b",
        normalized_column,
    ):
        return -1.0

    return 0.0


def _province_level_rows(
    frame: pd.DataFrame,
    work: pd.DataFrame,
    target: str,
) -> pd.DataFrame:
    """Avoid treating child-region rows as a province-level aggregate."""
    province_columns = _find_columns(frame, {"provinsi", "province"})
    subregion_columns = _find_columns(
        frame,
        {"kabupaten", "kab/kota", "kota"},
    )
    subregion_columns = [
        column
        for column in subregion_columns
        if column not in province_columns
    ]
    if not province_columns or not subregion_columns:
        return work

    aggregate_rows = pd.Series(True, index=work.index)
    aggregate_labels = {"", "-", "nan", "none", "total", "jumlah"}

    for column in subregion_columns:
        labels = work[column].astype(str).map(normalize_region)
        aggregate_rows &= (
            labels.isin(aggregate_labels)
            | labels.map(lambda label: regions_match(label, target))
        )

    return work[aggregate_rows]


def _numeric_series(series: pd.Series) -> pd.Series:
    if pd.api.types.is_numeric_dtype(series):
        return pd.to_numeric(series, errors="coerce")

    def parse(v):
        text = str(v or "").strip()
        if not text:
            return None

        text = re.sub(r"[^0-9,.\-]", "", text)
        if not text:
            return None

        if "," in text and "." in text:
            if text.rfind(",") > text.rfind("."):
                text = text.replace(".", "").replace(",", ".")
            else:
                text = text.replace(",", "")
        elif "," in text:
            text = text.replace(".", "").replace(",", ".")
        elif "." in text:
            if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", text):
                text = text.replace(".", "")

        try:
            return float(text)
        except Exception:
            return None

    return series.map(parse)


def extract_from_dataframes(
    frames: Iterable[pd.DataFrame],
    instruction: Instruction,
    tahun: int,
    source_type: str,
) -> ExtractionResult:
    best = None

    for frame_index, raw_df in enumerate(frames):
        if raw_df is None or raw_df.empty:
            continue

        df = _flatten_columns(raw_df)
        region_cols = _find_region_columns(df, instruction)
        year_cols = _find_columns(df, YEAR_HINTS)

        # Kolom yang header-nya berupa tahun (format long: wilayah di baris,
        # tahun di kolom), mis. ["2019","2020","2021",...].
        year_header_cols = [
            col for col in df.columns
            if re.fullmatch(r"20\d{2}", normalize_text(col))
        ]

        numeric_candidates = []
        metric_context = str(
            getattr(raw_df, "attrs", {}).get("metric_context", "")
        )
        if not _frame_metric_relevant(
            metric_context,
            df.columns,
            instruction.metric_terms,
        ):
            continue
        for col in df.columns:
            if col in year_cols and col not in year_header_cols:
                continue

            numeric = _numeric_series(df[col])
            ratio = numeric.notna().mean()
            if ratio >= 0.35:
                unit_score = _unit_score(col, instruction)
                if unit_score < 0:
                    continue

                numeric_candidates.append(
                    (
                        col,
                        numeric,
                        _metric_score(
                            col,
                            instruction.metric_terms,
                            metric_context,
                            instruction.raw,
                        ),
                        unit_score,
                    )
                )

        if not numeric_candidates:
            continue

        # Prioritaskan kolom nilai: (1) kolom tahun == tahun yang diminta
        # (long format), (2) yang juga kolom wilayah (wide format),
        # (3) yang bukan kolom tahun, (4) metric score tinggi.
        def _candidate_rank(item):
            col = item[0]
            col_year = _extract_year_from_column(col)
            exact_year = 1 if col_year == int(tahun) else 0
            is_region = 1 if col in region_cols else 0
            is_year_header = 1 if col in year_header_cols else 0
            is_year = 1 if col in year_cols else 0
            year_penalty = -1 if col_year and col_year != int(tahun) else 0
            return (
                -exact_year,
                year_penalty,
                -is_region,
                is_year_header,
                is_year,
                -item[3],
                -item[2],
                col,
            )

        numeric_candidates.sort(key=_candidate_rank)

        for value_col, numeric_series, metric_score, unit_score in numeric_candidates:
            col_year = _extract_year_from_column(value_col)
            if col_year and col_year != int(tahun):
                continue

            work = df.copy()
            work["__value__"] = numeric_series

            year_conf = 0.0
            if value_col in year_header_cols:
                year_conf = 0.20
            if year_cols:
                matched_year = pd.Series(False, index=work.index)
                for col in year_cols:
                    vals = work[col].astype(str).str.extract(
                        r"(\d{4})", expand=False
                    )
                    matched_year |= vals.eq(str(int(tahun)))
                if matched_year.any():
                    work = work[matched_year].copy()
                    year_conf = 0.20
                else:
                    continue
            elif year_conf == 0.0 and str(int(tahun)) in metric_context:
                # Dokumen edisi satu tahun menyebut tahun target di teks/judul
                # halaman meski tabel tidak memiliki kolom tahun terpisah.
                year_conf = 0.15

            region_values = {}
            region_conf = 0.0

            # Prioritas: baris "Total"/"Jumlah" untuk provinsi.
            total_row_value = None
            first_col = work.columns[0] if len(work.columns) > 0 else None
            if first_col is not None:
                first_col_norm = work[first_col].map(
                    lambda x: normalize_text(str(x or ""))
                )
                total_mask = first_col_norm.isin(["total", "jumlah"])
                if total_mask.any():
                    total_vals = work.loc[total_mask, "__value__"].dropna()
                    if not total_vals.empty:
                        total_row_value = float(total_vals.iloc[0])

            # Wide format: header kolom nilai adalah nama wilayah
            # (mis. kolom "KALIMANTAN SELATAN" berisi nilai per tahun).
            wide_target = None

            # Wide format hanya valid jika header kolom identik dengan nama
            # target wilayah setelah normalisasi. Hindari substring karena
            # judul metrik dapat memuat nama provinsi/kabupaten.
            for target in instruction.target_wilayahs:
                if regions_match(value_col, target):
                    wide_target = target
                    break

            if wide_target is not None:
                # Satu tabel wide dapat memiliki banyak kolom wilayah.
                # Kumpulkan semuanya dalam satu hasil, jangan hanya kolom
                # kandidat pertama yang kebetulan memperoleh ranking tertinggi.
                for target in instruction.target_wilayahs:
                    target_col = next(
                        (
                            col for col in region_cols
                            if regions_match(col, target)
                        ),
                        None,
                    )
                    if target_col is None:
                        continue

                    target_values = _numeric_series(work[target_col]).dropna()
                    if not target_values.empty:
                        region_values[target] = float(target_values.iloc[0])

                if region_values:
                    region_conf = 0.35
            elif region_cols:
                # Sel yang memuat nama lebih dari satu target wilayah
                # (sel gabungan multi-baris, mis. Tabel 56) ambigu: value
                # tidak bisa dipastikan milik wilayah mana — digit kolom
                # "NO" saja bisa menyatu jadi satu angka raksasa.
                ambiguous_by_col = {}
                for col in region_cols:
                    normalized_col = work[col].map(normalize_region)
                    hits = pd.Series(0, index=work.index)
                    for other in instruction.target_wilayahs:
                        other_bare = re.sub(
                            r"^(prov\.|kab\.|kota)\s+",
                            "",
                            normalize_region(other),
                        )
                        if not other_bare:
                            continue
                        hits = hits + normalized_col.str.contains(
                            re.escape(other_bare),
                            regex=True,
                            na=False,
                        ).astype(int)
                    ambiguous_by_col[col] = hits >= 2

                for target in instruction.target_wilayahs:
                    target_norm = normalize_region(target)
                    found_value = None

                    # Cek apakah target adalah provinsi (bukan kab/kota).
                    is_prov = target_norm.startswith("prov.")

                    # Jika provinsi dan ada Total row, pakai Total.
                    if is_prov and total_row_value is not None:
                        found_value = total_row_value

                    if found_value is None:
                        target_work = (
                            _province_level_rows(df, work, target)
                            if is_prov
                            else work
                        )
                        # Untuk target provinsi, semua pencocokan harus
                        # dilakukan pada target_work yang sudah membuang
                        # baris kab/kota. Kolom Provinsi boleh dipakai hanya
                        # setelah filter ini, sehingga label induk yang
                        # berulang pada baris kab/kota tidak dianggap agregat.
                        for col in region_cols:
                            labels = target_work[col].astype(str)
                            exact_mask = labels.map(
                                lambda label: regions_match(label, target)
                            )
                            exact = target_work[exact_mask]

                            if exact.empty:
                                # Fallback konservatif untuk label dengan
                                # tambahan keterangan; wajib diawali nama
                                # wilayah agar tidak cocok dengan substring.
                                bare = re.sub(
                                    r"^(prov\.|kab\.|kota)\s+",
                                    "",
                                    target_norm,
                                )
                                normalized = labels.map(normalize_region)
                                mask = normalized.str.contains(
                                    r"^" + re.escape(bare) + r"(?:\s|$)",
                                    regex=True,
                                    na=False,
                                )
                                ambiguous_mask = ambiguous_by_col[col].reindex(
                                    target_work.index,
                                    fill_value=False,
                                )
                                mask = mask & ~ambiguous_mask
                                exact = target_work[mask]

                            if not exact.empty:
                                values = exact["__value__"].dropna()
                                if not values.empty:
                                    found_value = float(values.iloc[0])
                                    break

                    if found_value is not None:
                        region_values[target] = found_value

                if region_values:
                    region_conf = 0.35
                else:
                    continue
            else:
                values = work["__value__"].dropna()
                if len(values) == 1:
                    if instruction.wants_multi_wilayah:
                        continue
                    region_values = {
                        instruction.target_wilayahs[0]: float(values.iloc[0])
                    }
                    region_conf = 0.20
                elif total_row_value is not None:
                    if instruction.wants_multi_wilayah:
                        continue
                    region_values = {
                        instruction.target_wilayahs[0]: total_row_value
                    }
                    region_conf = 0.25
                else:
                    continue

            missing_regions = [
                target
                for target in instruction.target_wilayahs
                if target not in region_values
            ]
            confidence = min(
                1.0,
                0.30
                + max(unit_score, 0.0) * 0.10
                + metric_score * 0.35
                + year_conf
                + region_conf,
            )
            # Wilayah yang memang tidak memiliki record dibiarkan kosong.
            # Kelengkapan pagination divalidasi terpisah di discovery layer.

            candidate = ExtractionResult(
                status="SUCCESS",
                value=(
                    region_values
                    if (
                        instruction.wants_multi_wilayah
                        or len(region_values) > 1
                    )
                    else next(iter(region_values.values()))
                ),
                confidence=confidence,
                source_type=source_type,
                message=(
                    f"Table {frame_index + 1}, kolom '{value_col}'"
                    if not missing_regions
                    else (
                        f"Table {frame_index + 1}, kolom '{value_col}'; "
                        f"{len(missing_regions)} wilayah belum ditemukan"
                    )
                ),
                evidence=[
                    f"value_column={value_col}",
                    f"metric_score={metric_score:.2f}",
                    f"unit_score={unit_score:.2f}",
                    f"regions={len(region_values)}",
                    f"missing_regions={len(missing_regions)}",
                ],
            )

            if best is None or candidate.confidence > best.confidence:
                best = candidate

    if best is None:
        return ExtractionResult(
            status="NEED_PARSER",
            confidence=0.0,
            source_type=source_type,
            message="Tidak menemukan tabel/kolom yang cukup yakin.",
        )

    return best
