import pandas as pd

from engine.instructions import parse_instruction
from engine.tabular import extract_from_dataframes, read_html_dataframes
from extractors.discovery import (
    _collect_links,
    _province_filter_from_instruction,
    _redact_url_query,
    extract_discovery,
)
from engine.detector import SourcePayload


INDICATOR = (
    "Timbulan Sampah Terolah di Fasilitas Pengolahan Sampah (%)"
)


def test_province_filter_uses_only_one_explicit_province():
    instruction = parse_instruction(
        f"{INDICATOR} Provinsi dan seluruh kabupaten/kota",
        cakupan_wilayah="ALL",
    )

    assert _province_filter_from_instruction(instruction) == (
        "Kalimantan Selatan"
    )


def _waste_frame(include_province_total=True):
    rows = [
        {
            "Tahun": 2025,
            "Provinsi": "Kalimantan Selatan",
            "Kabupaten / Kota": "Kab. Banjar",
            "Timbulan Sampah Tahunan (ton/tahun) (A)": 1000.0,
            "% Penanganan Sampah (C/A)": 35.0,
            "% Sampah Terkelola (B+C)/A": 51.0,
        },
        {
            "Tahun": 2025,
            "Provinsi": "Kalimantan Selatan",
            "Kabupaten / Kota": "Kab. Tanah Laut",
            "Timbulan Sampah Tahunan (ton/tahun) (A)": 2000.0,
            "% Penanganan Sampah (C/A)": 60.0,
            "% Sampah Terkelola (B+C)/A": 72.0,
        },
    ]
    if include_province_total:
        rows.append(
            {
                "Tahun": 2025,
                "Provinsi": "Kalimantan Selatan",
                "Kabupaten / Kota": "Prov. Kalimantan Selatan",
                "Timbulan Sampah Tahunan (ton/tahun) (A)": 3000.0,
                "% Penanganan Sampah (C/A)": 48.0,
                "% Sampah Terkelola (B+C)/A": 63.0,
            }
        )
    return pd.DataFrame(rows)


def test_percentage_scrape_selects_managed_waste_ratio():
    instruction = parse_instruction(
        INDICATOR,
        default_wilayah="Kab. Banjar",
    )

    result = extract_from_dataframes(
        [_waste_frame()],
        instruction,
        2025,
        "html",
    )

    assert result.status == "SUCCESS"
    assert result.value == 51.0
    assert "value_column=% sampah terkelola (b+c)/a" in result.evidence


def test_percentage_scrape_rejects_tonnage_table_without_treatment_ratio():
    frame = pd.DataFrame(
        [
            {
                "Tahun": 2024,
                "Provinsi": "Kalimantan Selatan",
                "Kabupaten / Kota": "Kab. Banjar",
                "Timbulan Sampah harian (ton)": 365.43,
                "Timbulan Sampah Tahunan (ton)": 133381.04,
            }
        ]
    )
    instruction = parse_instruction(
        INDICATOR,
        cakupan_wilayah="ALL",
    )

    result = extract_from_dataframes(
        [frame],
        instruction,
        2024,
        "html",
    )

    assert result.status == "NEED_PARSER"
    assert result.value is None


def test_html_reader_infers_indonesian_decimal_and_thousands_separators():
    frames = read_html_dataframes(
        """
        <table>
          <tr><th>Timbulan</th><th>% Penanganan</th></tr>
          <tr><td>35.331,12</td><td>0,05</td></tr>
        </table>
        """
    )

    assert frames[0].iloc[0, 0] == 35331.12
    assert frames[0].iloc[0, 1] == 0.05


def test_network_evidence_redacts_sensitive_query_parameters():
    result = _redact_url_query(
        "https://example.test/data?year=2025&api_key=secret-value&key=secret"
    )

    assert "year=2025" in result
    assert "secret-value" not in result
    assert "key=%5BREDACTED%5D" in result


def test_link_discovery_ignores_generic_menu_terms_for_specific_metrics():
    instruction = parse_instruction(
        INDICATOR,
        default_wilayah="Prov. Kalimantan Selatan",
    )
    html = """
      <a href="/portal-indikatif/fasilitas/bank-sampah">Bank Sampah</a>
      <a href="/portal-indikatif/data/komposisi-sampah">Komposisi Sampah</a>
      <a href="/portal-indikatif/data/timbulan-sampah">Timbulan Sampah</a>
    """

    links = _collect_links(
        html,
        "https://sampahnasional.kemenlh.go.id/",
        instruction,
    )

    assert links == [
        "https://sampahnasional.kemenlh.go.id/portal-indikatif/data/timbulan-sampah"
    ]


def test_link_discovery_bounds_timeouts_and_returns_incomplete_status(
    monkeypatch,
):
    import requests
    from extractors import flip_pdf

    attempted = []
    links = [
        f"https://example.test/data/{index}"
        for index in range(6)
    ]
    payload = SourcePayload(
        url="https://example.test/catalog",
        final_url="https://example.test/catalog",
        kind="json",
        content=b"{}",
        content_type="application/json",
    )
    instruction = parse_instruction(INDICATOR)

    monkeypatch.setattr(flip_pdf, "extract_flip_pdf", lambda *_args: None)
    monkeypatch.setattr(
        "extractors.discovery._collect_links",
        lambda *_args: links,
    )

    def timeout_fetch(link):
        attempted.append(link)
        raise requests.Timeout("read timed out")

    monkeypatch.setattr(
        "extractors.discovery._fetch_link",
        timeout_fetch,
    )

    result = extract_discovery(payload, instruction, 2025, depth=1)

    assert result.status == "LINK_TIDAK_LENGKAP"
    assert len(attempted) == 4
    assert "discovery_link_timeouts=4" in result.evidence


def test_numeric_series_preserves_dot_decimal_values():
    from engine.tabular import _numeric_series

    parsed = _numeric_series(pd.Series(["1.25", "1.234"]))

    assert parsed.tolist() == [1.25, 1234.0]


def test_province_is_not_guessed_from_its_child_city_rows():
    instruction = parse_instruction(
        INDICATOR,
        default_wilayah="Prov. Kalimantan Selatan",
    )

    result = extract_from_dataframes(
        [_waste_frame(include_province_total=False)],
        instruction,
        2025,
        "html",
    )

    assert result.status == "NEED_PARSER"
    assert result.value is None


def test_partial_region_table_is_success_with_missing_regions():
    instruction = parse_instruction(
        "Timbulan Sampah Terolah di Fasilitas Pengolahan Sampah (%) "
        "Provinsi dan seluruh kabupaten/kota",
        cakupan_wilayah="ALL",
    )

    result = extract_from_dataframes(
        [_waste_frame(include_province_total=False)],
        instruction,
        2025,
        "html",
    )

    assert result.status == "SUCCESS"
    assert result.value["Kab. Banjar"] == 51.0
    assert int(next(
        item.split("=", 1)[1]
        for item in result.evidence
        if item.startswith("missing_regions=")
    )) > 0


def test_discovery_skips_screenshot_ocr_when_html_table_is_present(
    monkeypatch,
):
    table_html = _waste_frame(include_province_total=False).to_html(
        index=False
    )
    payload = SourcePayload(
        url="https://example.test/data",
        final_url="https://example.test/data",
        kind="html",
        content=table_html.encode("utf-8"),
        content_type="text/html",
    )
    instruction = parse_instruction(
        "Timbulan Sampah Terolah di Fasilitas Pengolahan Sampah (%) "
        "Provinsi dan seluruh kabupaten/kota",
        cakupan_wilayah="ALL",
    )

    from extractors import browser, flip_pdf, pdf

    monkeypatch.setattr(flip_pdf, "extract_flip_pdf", lambda *_args: None)
    monkeypatch.setattr(
        browser,
        "render_page_capture_network",
        lambda *_args, **_kwargs: (
            table_html,
            [],
            b"unused screenshot",
            33,
            True,
        ),
    )
    monkeypatch.setattr(
        pdf,
        "ocr_image",
        lambda *_args: (_ for _ in ()).throw(
            AssertionError("HTML table must be extracted before OCR")
        ),
    )
    monkeypatch.setattr(
        "extractors.discovery._collect_links",
        lambda *_args: (_ for _ in ()).throw(
            AssertionError("complete paginated tables must return before link search")
        ),
    )

    result = extract_discovery(payload, instruction, 2025)

    assert result.status == "SUCCESS"
    assert result.value["Kab. Banjar"] == 51.0


def test_incomplete_paginated_table_returns_review_without_link_crawling(
    monkeypatch,
):
    table_html = _waste_frame(include_province_total=False).to_html(
        index=False
    )
    payload = SourcePayload(
        url="https://example.test/data",
        final_url="https://example.test/data",
        kind="html",
        content=table_html.encode("utf-8"),
        content_type="text/html",
    )
    instruction = parse_instruction(
        "Timbulan Sampah Terolah di Fasilitas Pengolahan Sampah (%) "
        "Provinsi dan seluruh kabupaten/kota",
        cakupan_wilayah="ALL",
    )

    from extractors import browser, flip_pdf

    monkeypatch.setattr(flip_pdf, "extract_flip_pdf", lambda *_args: None)
    monkeypatch.setattr(
        browser,
        "render_page_capture_network",
        lambda *_args, **_kwargs: (
            table_html,
            [],
            b"",
            2,
            False,
        ),
    )
    monkeypatch.setattr(
        "extractors.discovery._collect_links",
        lambda *_args: (_ for _ in ()).throw(
            AssertionError("partial table result must not trigger link crawling")
        ),
    )

    result = extract_discovery(payload, instruction, 2025)

    assert result.status == "REVIEW"
    assert "table_pagination_complete=false; pages=2" in result.evidence


def test_relevant_html_table_prevents_network_json_fallback(monkeypatch):
    table_html = _waste_frame(include_province_total=False).to_html(
        index=False
    )
    payload = SourcePayload(
        url="https://example.test/data",
        final_url="https://example.test/data",
        kind="html",
        content=table_html.encode("utf-8"),
        content_type="text/html",
    )
    instruction = parse_instruction(
        INDICATOR,
        default_wilayah="Prov. Kalimantan Selatan",
    )

    from extractors import browser, flip_pdf

    monkeypatch.setattr(flip_pdf, "extract_flip_pdf", lambda *_args: None)
    monkeypatch.setattr(
        browser,
        "render_page_capture_network",
        lambda *_args, **_kwargs: (
            table_html,
            [("https://example.test/data?key=secret", b"{}", "application/json")],
            b"",
            1,
            True,
        ),
    )

    def fail_if_network_is_used(*_args, **_kwargs):
        raise AssertionError("relevant table must be preferred over JSON")

    monkeypatch.setattr(
        "extractors.discovery._extract_json_result",
        fail_if_network_is_used,
    )

    result = extract_discovery(payload, instruction, 2025)

    assert result.status == "NEED_PARSER"
