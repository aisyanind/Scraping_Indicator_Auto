"""Konektor API Satu Data KLH untuk ekstraksi IKLH.

Kompatibel dengan pemanggilan registry lama:
    scrape_satudata_iklh(url, tahun, description=..., wilayah=...)

Juga menerima instruction secara opsional jika router/registry meneruskannya.

Konektor ini:
- membaca domain dan slug dari URL dataset;
- menemukan dataset melalui katalog publik portal;
- memisahkan dataset provinsi dan kabupaten/kota;
- mengambil tabel dengan parameter tahun, sheet, page, dan limit;
- mencoba tanpa parameter sheet hanya jika portal menyatakan NO_TABLE_DATA;
- menampilkan diagnostik lengkap agar error API tidak tersembunyi;
- mengembalikan ExtractionResult sesuai kontrak proyek.
"""
from __future__ import annotations

import json
import re
import traceback
from urllib.parse import urlparse, unquote

import requests

from models import STATUS_NEED_PARSER, STATUS_SUKSES, ExtractionResult
from sources.satudata_normalizer import normalize_iklh_rows

TIMEOUT = (10, 60)
PAGE_LIMIT = 100
USER_AGENT = "Mozilla/5.0 (compatible; ScrapingIndikatorAuto/1.0)"
PROVINCE_CANONICAL = "Prov. Kalimantan Selatan"


def _origin_from_url(url: str) -> str:
    parsed = urlparse(str(url or ""))
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"URL dataset Satu Data tidak valid: {url!r}")
    return f"{parsed.scheme}://{parsed.netloc}"


def _slug_from_url(url: str) -> str:
    parts = [unquote(part) for part in urlparse(str(url)).path.split("/") if part]
    if "dataset" not in parts:
        raise ValueError("URL bukan halaman dataset Satu Data (/dataset/...).")
    index = parts.index("dataset")
    if index + 1 >= len(parts):
        raise ValueError("Slug dataset tidak ditemukan pada URL.")
    return parts[index + 1]


def _norm(value) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).strip()


def _tokens(value) -> set[str]:
    return {token for token in _norm(value).split() if len(token) > 1}


def _jaccard(left, right) -> float:
    a, b = _tokens(left), _tokens(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _dataset_list(payload):
    """Terima beberapa bentuk pembungkus katalog tanpa mengasumsikan satu schema."""
    if isinstance(payload, list):
        return payload
    if not isinstance(payload, dict):
        return []
    for key in ("datasets", "data", "items", "results"):
        value = payload.get(key)
        if isinstance(value, list):
            return value
        if isinstance(value, dict):
            for nested_key in ("datasets", "items", "data", "results"):
                nested = value.get(nested_key)
                if isinstance(nested, list):
                    return nested
    return []


def _resolve_dataset(datasets, slug):
    """Cocokkan slug URL ke judul/slug/id katalog; tolak hasil ambigu."""
    slug_norm = _norm(slug)
    slug_tokens = _tokens(slug)
    ranked = []
    for item in datasets:
        if not isinstance(item, dict):
            continue
        title = item.get("title") or item.get("name") or item.get("nama") or ""
        item_slug = item.get("slug") or item.get("url_slug") or ""
        item_id = item.get("id") or item.get("dataset_id") or ""
        if slug_norm and slug_norm in {_norm(item_slug), _norm(item_id)}:
            return item
        title_tokens = _tokens(title)
        candidates = [title_tokens, _tokens(item_slug)]
        score = max(
            (len(slug_tokens & candidate) / max(len(slug_tokens | candidate), 1)
             for candidate in candidates if candidate),
            default=0.0,
        )
        # Slug IKLH harus tetap mengandung jangkar lingkungan/IKLH.
        if "iklh" in slug_tokens and not ({"iklh", "lingkungan"} & title_tokens):
            continue
        ranked.append((score, item))
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    if not ranked or ranked[0][0] < 0.20:
        titles = [str(x.get("title") or x.get("name") or "") for _, x in ranked[:5]]
        raise ValueError(
            f"Dataset tidak ditemukan dari slug '{slug}'. "
            f"Kandidat teratas: {titles}"
        )
    if len(ranked) > 1 and abs(ranked[0][0] - ranked[1][0]) < 1e-9:
        raise ValueError(
            "Slug URL cocok dengan beberapa dataset pada skor sama: "
            + repr([x.get("title") for score, x in ranked[:5]])
        )
    return ranked[0][1]


def _dataset_title(dataset) -> str:
    return str(dataset.get("title") or dataset.get("name") or dataset.get("nama") or "")


def _dataset_id(dataset):
    value = dataset.get("id") or dataset.get("dataset_id") or dataset.get("uuid")
    if not value:
        raise ValueError(f"Metadata dataset tidak memiliki ID: {_dataset_title(dataset)!r}")
    return str(value)


def _is_kabkota_dataset(dataset) -> bool:
    title = _norm(_dataset_title(dataset))
    return any(term in title for term in ("kabupaten kota", "kabupaten dan kota", "kab kota", "kabkota", "kabupaten kota"))


def _related_datasets(datasets, selected):
    """Cari pasangan dataset provinsi dan kabupaten/kota berdasarkan judul."""
    selected_title = _dataset_title(selected)
    selected_is_kab = _is_kabkota_dataset(selected)
    base_tokens = _tokens(selected_title) - {"kabupaten", "kota", "dan", "per"}
    candidates = []
    for item in datasets:
        if not isinstance(item, dict) or not (item.get("id") or item.get("dataset_id")):
            continue
        title = _dataset_title(item)
        if not title:
            continue
        score = _jaccard(" ".join(base_tokens), title)
        if score >= 0.35 and ({"iklh", "lingkungan"} & _tokens(title)):
            candidates.append((score, item))
    province = selected if not selected_is_kab else None
    kabkota = selected if selected_is_kab else None
    for score, item in sorted(candidates, key=lambda pair: pair[0], reverse=True):
        if _is_kabkota_dataset(item):
            if kabkota is None or score > _jaccard(selected_title, _dataset_title(kabkota)):
                kabkota = item
        elif province is None:
            province = item
    return province, kabkota


def _file_metadata_for_year(dataset, year):
    files = dataset.get("files") or dataset.get("documents") or []
    if isinstance(files, dict):
        files = list(files.values())
    if not isinstance(files, list):
        return None
    for item in files:
        if not isinstance(item, dict):
            continue
        year_value = item.get("tahun") or item.get("year") or item.get("period")
        if str(year) == str(year_value):
            return item
        label = " ".join(str(item.get(key) or "") for key in ("name", "title", "filename", "sheet"))
        if re.search(rf"(?<!\d){int(year)}(?!\d)", label):
            return item
    return None


def _sheet_candidates(dataset, year, level):
    meta = _file_metadata_for_year(dataset, year)
    if meta:
        for key in ("sheet", "sheet_name", "name", "title", "filename", "file_name"):
            value = str(meta.get(key) or "").strip()
            if value:
                value = re.sub(r"\.(xlsx|xls|csv)$", "", value, flags=re.I).strip()
                if value:
                    return [value]
    if level == "provinsi":
        return [f"IKLH PROVINSI {year}"]
    return [f"IKLH KABUPATEN KOTA {year}", f"IKLH KABUPATEN/KOTA {year}"]


def _response_error_detail(response):
    try:
        body = response.json()
    except Exception:
        body = (response.text or "")[:1000]
    return f"HTTP {response.status_code}; response={body!r}"


def _request_table(session, endpoint, year, sheet):
    params = {"page": 1, "limit": PAGE_LIMIT, "tahun": int(year)}
    if sheet:
        params["sheet"] = sheet
    all_rows = []
    while True:
        response = session.get(endpoint, params=params, timeout=TIMEOUT)
        if response.status_code >= 400:
            raise requests.HTTPError(_response_error_detail(response), response=response)
        try:
            payload = response.json()
        except ValueError as exc:
            raise ValueError(f"Respons endpoint tabel bukan JSON valid: {exc}") from exc
        if not isinstance(payload, dict):
            raise ValueError(f"Format payload tabel tidak dikenal: {type(payload).__name__}")
        rows = payload.get("data")
        if not isinstance(rows, list):
            raise ValueError(
                "Respons API tidak memiliki array 'data'. "
                f"Kunci respons: {list(payload.keys())}"
            )
        all_rows.extend(row for row in rows if isinstance(row, dict))
        try:
            pages = max(1, int(payload.get("pages") or 1))
        except (TypeError, ValueError):
            pages = 1
        page = int(params["page"])
        if not rows or page >= pages:
            break
        params["page"] = page + 1
    return all_rows


def _fetch_table(session, origin, dataset, year, level):
    dataset_id = _dataset_id(dataset)
    endpoint = f"{origin}/api/v1/datasets/{dataset_id}/table"
    sheets = _sheet_candidates(dataset, year, level)
    errors = []
    for sheet in sheets + [None]:
        try:
            rows = _request_table(session, endpoint, year, sheet)
            if rows:
                print(
                    f"[SATUDATA-API] Tabel ditemukan: level={level}, "
                    f"tahun={year}, sheet={sheet!r}, rows={len(rows)}"
                )
                return rows
            errors.append(f"sheet={sheet!r}: respons data kosong")
        except requests.HTTPError as exc:
            errors.append(f"sheet={sheet!r}: {exc}")
            # Coba sheet berikutnya hanya untuk 404/no-table-data.
            response = getattr(exc, "response", None)
            code = None
            if response is not None:
                try:
                    code = response.json().get("error", {}).get("code")
                except Exception:
                    pass
            if response is not None and response.status_code != 404:
                raise
            if code not in (None, "NO_TABLE_DATA"):
                raise
        except Exception as exc:
            errors.append(f"sheet={sheet!r}: {type(exc).__name__}: {exc}")
            raise
    raise ValueError(
        f"Tidak berhasil membaca tabel dataset '{_dataset_title(dataset)}' "
        f"untuk tahun {year}. Detail: {' | '.join(errors)}"
    )


def _target_regions(instruction=None, wilayah=None):
    targets = list(getattr(instruction, "target_wilayahs", []) or []) if instruction else []
    if targets:
        return targets
    if isinstance(wilayah, (list, tuple, set)):
        return [str(item) for item in wilayah if str(item).strip()]
    if wilayah and _norm(wilayah) not in {"auto", "all", "semua", ""}:
        return [str(wilayah)]
    return []


def scrape_satudata_iklh(url, tahun, description=None, wilayah=None, instruction=None):
    """Ambil satu tahun IKLH dan kembalikan ExtractionResult.

    Parameter description/wilayah kompatibel dengan registry yang saat ini
    meneruskan kedua argumen tersebut. `instruction` bersifat opsional.
    """
    print("    [SATUDATA-API] Memulai pengambilan IKLH melalui API...")
    try:
        year = int(tahun)
        origin = _origin_from_url(url)
        slug = _slug_from_url(url)
        print(f"[SATUDATA-API] URL slug={slug!r}; tahun={year}")

        session = requests.Session()
        session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        })

        catalog_url = f"{origin}/api/v1/portal/datasets"
        catalog_response = session.get(catalog_url, timeout=TIMEOUT)
        if catalog_response.status_code >= 400:
            raise requests.HTTPError(_response_error_detail(catalog_response), response=catalog_response)
        catalog_payload = catalog_response.json()
        datasets = _dataset_list(catalog_payload)
        print(f"[SATUDATA-API] Katalog: {len(datasets)} dataset ditemukan.")
        if not datasets:
            keys = list(catalog_payload.keys()) if isinstance(catalog_payload, dict) else []
            raise ValueError(f"Katalog tidak berisi daftar dataset. Tipe={type(catalog_payload).__name__}, keys={keys}")

        selected = _resolve_dataset(datasets, slug)
        province_ds, kabkota_ds = _related_datasets(datasets, selected)
        print(
            "[SATUDATA-API] Dataset terpilih: "
            f"{_dataset_title(selected)!r} (id={_dataset_id(selected)})"
        )
        print(
            "[SATUDATA-API] Dataset pasangan: "
            f"provinsi={_dataset_title(province_ds) if province_ds else None!r}; "
            f"kab/kota={_dataset_title(kabkota_ds) if kabkota_ds else None!r}"
        )
        if province_ds is None:
            raise ValueError("Dataset IKLH tingkat provinsi tidak ditemukan dari katalog.")

        targets = _target_regions(instruction, wilayah)
        target_norms = {_norm(item) for item in targets}
        desc_norm = _norm(description)
        wants_kab = (
            any("kab" in item or "kota" in item for item in target_norms)
            or any(term in desc_norm for term in ("kabupaten kota", "kab kota", "seluruh kab", "14 wilayah"))
        )
        wants_prov = (
            not targets
            or any("prov" in item or "kalimantan selatan" in item for item in target_norms)
            or "provinsi" in desc_norm
        )
        # Pada cakupan AUTO 14 wilayah, deskripsi/target biasanya memuat
        # kabupaten dan kota. Bila target tidak diberikan, ambil kedua level.
        if not targets and not wants_kab:
            wants_kab = kabkota_ds is not None
        if wants_kab and kabkota_ds is None:
            raise ValueError("Dataset IKLH kabupaten/kota tidak ditemukan dari katalog.")

        values = {}
        evidence = [
            f"catalog_count={len(datasets)}",
            f"dataset_provinsi={_dataset_id(province_ds)}",
        ]
        if wants_prov:
            province_rows = _fetch_table(session, origin, province_ds, year, "provinsi")
            province_values = normalize_iklh_rows(
                province_rows, year, "provinsi", targets or None
            )
            values.update(province_values)
            evidence.append(f"province_rows={len(province_rows)}")

        if wants_kab:
            kab_rows = _fetch_table(session, origin, kabkota_ds, year, "kabupaten_kota")
            kab_values = normalize_iklh_rows(
                kab_rows, year, "kabupaten_kota", targets or None
            )
            values.update(kab_values)
            evidence.extend([
                f"dataset_kabupaten_kota={_dataset_id(kabkota_ds)}",
                f"kabkota_rows={len(kab_rows)}",
            ])

        if not values:
            raise ValueError(
                f"API berhasil merespons tetapi tidak ada nilai IKLH cocok untuk tahun {year}. "
                f"targets={targets!r}; wants_prov={wants_prov}; wants_kab={wants_kab}"
            )

        if targets:
            wanted = {_norm(item) for item in targets}
            found = {_norm(item) for item in values}
            missing = sorted(wanted - found)
            if missing:
                print(f"[SATUDATA-API] Wilayah target belum ditemukan: {missing}")
                evidence.append(f"missing_targets={len(missing)}")

        evidence.extend([f"year={year}", f"matched_regions={len(values)}", "pagination=enabled"])
        print(f"[SATUDATA-API] Normalisasi berhasil: {len(values)} wilayah untuk {year}.")
        return ExtractionResult(
            status=STATUS_SUKSES,
            value=values,
            confidence=0.98,
            source_type="satudata_iklh_api",
            message=f"Data IKLH tahun {year} berhasil diambil melalui API Satu Data KLH.",
            evidence=evidence,
        )

    except Exception as exc:
        print(f"[SATUDATA-API] GAGAL: {type(exc).__name__}: {exc}")
        traceback.print_exc()
        return ExtractionResult(
            status=STATUS_NEED_PARSER,
            value=None,
            confidence=0.0,
            source_type="satudata_iklh_api",
            message=(
                f"Pengambilan IKLH melalui API Satu Data gagal: "
                f"{type(exc).__name__}: {exc}"
            ),
            evidence=["source=SATUDATA_IKLH_API", "fallback_manual=disabled"],
        )
