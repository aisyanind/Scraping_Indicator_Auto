import base64
import json
import math
import re
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from selenium import webdriver
from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait

from engine.tabular import extract_from_dataframes, read_html_dataframes
from models import ExtractionResult


BROWSER_RETRIES = 2
MAX_TABLE_PAGES = 40
TABLE_READY_TIMEOUT = 8


def _chrome_options():
    options = webdriver.ChromeOptions()
    options.page_load_strategy = "eager"
    options.add_argument("--headless=new")
    options.add_argument("--disable-gpu")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-extensions")
    options.add_argument("--disable-background-networking")
    options.add_argument("--no-first-run")
    options.add_argument("--window-size=1920,1080")
    options.add_argument("--log-level=3")
    options.set_capability(
        "goog:loggingPrefs",
        {"performance": "ALL"},
    )
    return options


def _wait_document_ready(driver, timeout=45):
    WebDriverWait(driver, timeout).until(
        lambda d: d.execute_script("return document.readyState")
        in {"interactive", "complete"}
    )


def _safe_get(driver, url):
    """
    Navigasi toleran terhadap page-load timeout. Jika Chrome masih hidup,
    halaman boleh diproses setelah DOM interactive meskipun event load lambat.
    """
    try:
        driver.get(url)
    except TimeoutException:
        # Timeout navigasi tidak selalu berarti sesi Chrome mati.
        state = driver.execute_script("return document.readyState")
        if state not in {"interactive", "complete"}:
            _wait_document_ready(driver, timeout=20)
        return

    _wait_document_ready(driver, timeout=45)


def _remove_year_param(url):
    parts = urlsplit(url)
    query = urlencode(
        [
            (key, value)
            for key, value in parse_qsl(
                parts.query,
                keep_blank_values=True,
            )
            if key.lower() != "year"
        ]
    )
    return urlunsplit(
        (
            parts.scheme,
            parts.netloc,
            parts.path,
            query,
            parts.fragment,
        )
    )


def _close_simple_overlay(driver):
    try:
        for button in driver.find_elements(By.TAG_NAME, "button"):
            if (
                button.is_displayed()
                and button.text.strip().lower() in {"tutup", "close"}
            ):
                button.click()
                return
    except WebDriverException:
        return


def _visible_table_text(driver):
    return driver.execute_script(
        """
        const table = document.querySelector('table');
        if (table) return table.innerText || '';
        return document.body ? document.body.innerText.slice(0, 5000) : '';
        """
    ) or ""


def _page_year_evidence(driver):
    """Baca tahun yang benar-benar tampil pada judul dan header tabel."""
    try:
        return driver.execute_script(
            """
            const heading = Array.from(document.querySelectorAll('h1'))
              .map(el => (el.innerText || el.textContent || '').trim())
              .filter(Boolean)
              .join(' | ');
            const table = document.querySelector('#data-table') ||
                          document.querySelector('table');
            const tableHeader = table
              ? (table.querySelector('thead')?.innerText || '').trim()
              : '';
            const tablePreview = table
              ? (table.innerText || '').slice(0, 1600)
              : '';
            return {
              heading: heading,
              table_header: tableHeader,
              table_preview: tablePreview
            };
            """
        ) or {}
    except WebDriverException:
        return {}


def _page_header_has_year(driver, year):
    evidence = _page_year_evidence(driver)
    text = " ".join(
        str(evidence.get(key) or "")
        for key in ("heading", "table_header", "table_preview")
    )
    return bool(
        re.search(
            rf"(?<!\d){re.escape(str(year))}(?!\d)",
            text,
        )
    )


def _find_react_select_year_control(driver):
    """
    Temukan React Select tahun BPS.

    Input React Select memang sengaja dibuat opacity: 0. Karena itu,
    visibilitas harus diperiksa pada wrapper/control yang terlihat,
    bukan pada input[role=combobox] itu sendiri.
    """
    try:
        inputs = driver.find_elements(
            By.CSS_SELECTOR,
            'input[role="combobox"]',
        )
    except WebDriverException:
        return None

    for input_element in inputs:
        try:
            container = driver.execute_script(
                """
                return arguments[0].closest('div[class*="container"]');
                """,
                input_element,
            )
            if container is None or not container.is_displayed():
                continue

            control = driver.execute_script(
                """
                return arguments[0].querySelector('div[class*="-control"]');
                """,
                container,
            )
            if control is None or not control.is_displayed():
                continue

            selected = driver.execute_script(
                """
                const value = arguments[0].querySelector(
                  '[class*="singleValue"]'
                );
                return (value?.innerText || value?.textContent || '').trim();
                """,
                control,
            )
            if re.fullmatch(r"(?:19|20)\d{2}", str(selected or "")):
                return input_element, control, str(selected)
        except WebDriverException:
            # React dapat mengganti node saat menu dibuka; coba input lain.
            continue

    return None


def _find_visible_year_option(driver, year):
    """Temukan opsi React Select yang teksnya sama persis dengan tahun."""
    try:
        options = driver.find_elements(
            By.CSS_SELECTOR,
            '[role="option"]',
        )
    except WebDriverException:
        return None

    for option in options:
        try:
            if not option.is_displayed():
                continue
            text = re.sub(r"\s+", " ", option.text or "").strip()
            if text == str(year):
                return option
        except WebDriverException:
            continue

    return None


def _click_safely(driver, element):
    """Klik elemen; gunakan native DOM click bila Selenium terhalang overlay."""
    try:
        element.click()
    except WebDriverException:
        driver.execute_script("arguments[0].click();", element)


def _wait_for_page_year(driver, year, timeout=30, context="tabel BPS"):
    try:
        WebDriverWait(
            driver,
            timeout,
            poll_frequency=0.5,
        ).until(lambda d: _page_header_has_year(d, year))
    except TimeoutException as error:
        evidence = _page_year_evidence(driver)
        heading = str(evidence.get("heading") or "").strip()
        table_header = str(
            evidence.get("table_header") or ""
        ).strip()
        raise TimeoutException(
            f"Tahun target {year} belum terverifikasi pada {context}. "
            f"Judul={heading[:220]!r}; "
            f"header_tabel={table_header[:220]!r}."
        ) from error


def _wait_for_react_select_year(driver, year, timeout=30):
    def selected_and_header_match(current_driver):
        state = _find_react_select_year_control(current_driver)
        if state is None:
            return False
        _input, _control, selected = state
        return (
            selected == str(year)
            and _page_header_has_year(current_driver, year)
        )

    try:
        WebDriverWait(
            driver,
            timeout,
            poll_frequency=0.5,
        ).until(selected_and_header_match)
    except TimeoutException as error:
        state = _find_react_select_year_control(driver)
        selected = state[2] if state else "tidak terbaca"
        evidence = _page_year_evidence(driver)
        heading = str(evidence.get("heading") or "").strip()
        table_header = str(
            evidence.get("table_header") or ""
        ).strip()
        raise TimeoutException(
            f"Pemilihan tahun React Select tidak terverifikasi. "
            f"Target={year}; dropdown={selected}; "
            f"judul={heading[:220]!r}; "
            f"header_tabel={table_header[:220]!r}."
        ) from error


def _select_react_select_year(driver, year, wait_seconds=3):
    """Pilih tahun pada React Select BPS dan verifikasi perubahan tabel."""
    state = _find_react_select_year_control(driver)
    if state is None:
        return None

    input_element, control, selected = state
    if (
        selected == str(year)
        and _page_header_has_year(driver, year)
    ):
        return "react_select_already_selected"

    driver.execute_script(
        "arguments[0].scrollIntoView({block: 'center'});",
        control,
    )
    _click_safely(driver, control)

    option = _find_visible_year_option(driver, year)

    # Jika opsi belum terlihat, gunakan input internal React Select
    # untuk memfilter daftar. Input dapat ber-opacity: 0, tetapi tetap
    # menerima keyboard ketika control memperoleh fokus.
    if option is None:
        try:
            driver.execute_script(
                "arguments[0].focus();",
                input_element,
            )
            active = driver.switch_to.active_element
            active.send_keys(Keys.CONTROL, "a")
            active.send_keys(str(year))
        except WebDriverException:
            # Alternatif: kirim keyboard langsung ke input combobox.
            input_element.send_keys(Keys.CONTROL, "a")
            input_element.send_keys(str(year))

        try:
            option = WebDriverWait(
                driver,
                max(5, wait_seconds * 2),
                poll_frequency=0.25,
            ).until(
                lambda d: _find_visible_year_option(d, year)
            )
        except TimeoutException as error:
            raise TimeoutException(
                f"Opsi tahun {year} tidak ditemukan pada React Select BPS."
            ) from error

    _click_safely(driver, option)
    _wait_for_react_select_year(driver, year, timeout=30)
    return "react_select"


def _select_year_in_browser(driver, url, tahun, wait_seconds=3):
    """
    Pilih tahun melalui kontrol halaman. Mendukung tombol tahun dan select.
    Jika kontrol tidak ditemukan, URL asli dengan ?year=... dicoba kembali.
    """
    year = str(tahun)
    base_url = _remove_year_param(url)

    if base_url != getattr(driver, "current_url", ""):
        _safe_get(driver, base_url)
        time.sleep(min(wait_seconds, 2))

    _close_simple_overlay(driver)
    before_text = _visible_table_text(driver)

    # Pola 1: dropdown <select><option>2025</option></select>.
    try:
        for select_element in driver.find_elements(By.TAG_NAME, "select"):
            options = select_element.find_elements(By.TAG_NAME, "option")
            for option in options:
                option_text = (option.text or "").strip()
                option_value = (option.get_attribute("value") or "").strip()
                if option_text == year or option_value == year:
                    selected_value = option_value or year
                    driver.execute_script(
                        """
                        const el = arguments[0];
                        el.value = arguments[1];
                        el.dispatchEvent(new Event('input', {bubbles: true}));
                        el.dispatchEvent(new Event('change', {bubbles: true}));
                        """,
                        select_element,
                        selected_value,
                    )
                    _wait_for_page_year(
                        driver,
                        year,
                        timeout=max(10, wait_seconds * 6),
                        context="header tabel setelah pemilihan <select>",
                    )
                    return "select"
    except WebDriverException:
        raise

    # Pola 2: React Select yang dipakai halaman tabel statistik BPS.
    # Input combobox-nya transparan (opacity: 0), sehingga yang diklik
    # adalah wrapper control yang terlihat.
    react_select_method = _select_react_select_year(
        driver,
        year,
        wait_seconds=wait_seconds,
    )
    if react_select_method:
        return react_select_method

    # Pola 3: tombol pilihan tahun.
    try:
        year_buttons = driver.find_elements(
            By.XPATH,
            f"//*[self::button or @role='button'][normalize-space(.)='{year}']",
        )
        for button in year_buttons:
            if not button.is_displayed():
                continue

            classes = button.get_attribute("class") or ""
            aria_pressed = (
                button.get_attribute("aria-pressed") or ""
            ).lower()
            is_selected = (
                "bg-main-light" in classes
                or "selected" in classes.lower()
                or aria_pressed == "true"
            )
            if not is_selected:
                driver.execute_script("arguments[0].click();", button)

            _wait_for_page_year(
                driver,
                year,
                timeout=max(10, wait_seconds * 6),
                context="header tabel setelah pemilihan tombol tahun",
            )
            return "button"
    except WebDriverException:
        raise

    # Pola 4: coba query year hanya sebagai fallback. Query tidak dianggap
    # berhasil sampai judul/header tabel benar-benar menampilkan tahun target.
    if url != getattr(driver, "current_url", ""):
        _safe_get(driver, url)
        time.sleep(wait_seconds)
        _wait_for_page_year(
            driver,
            year,
            timeout=max(10, wait_seconds * 6),
            context="header tabel setelah fallback query year",
        )
        return "query"

    after_text = _visible_table_text(driver)
    if (
        after_text != before_text
        and _page_header_has_year(driver, year)
    ):
        return "already_loaded"

    evidence = _page_year_evidence(driver)
    raise TimeoutException(
        f"Kontrol tahun tidak ditemukan atau tahun target {year} belum "
        "terpilih. "
        f"Judul={str(evidence.get('heading') or '')[:220]!r}; "
        f"header_tabel={str(evidence.get('table_header') or '')[:220]!r}."
    )


def _has_year_control(driver, year):
    year = str(year)
    for select_element in driver.find_elements(By.TAG_NAME, "select"):
        for option in select_element.find_elements(By.TAG_NAME, "option"):
            if (
                (option.text or "").strip() == year
                or (option.get_attribute("value") or "").strip() == year
            ):
                return True

    if _find_react_select_year_control(driver) is not None:
        return True

    return any(
        button.is_displayed()
        for button in driver.find_elements(
            By.XPATH,
            f"//*[self::button or @role='button'][normalize-space(.)='{year}']",
        )
    )


def _run_with_chrome(operation, label):
    errors = []

    for attempt in range(1, BROWSER_RETRIES + 1):
        driver = None
        try:
            driver = webdriver.Chrome(options=_chrome_options())
            return operation(driver)
        except (TimeoutException, WebDriverException) as error:
            detail = (
                f"{error.__class__.__name__}: "
                f"{str(error).splitlines()[0][:180]}"
            )
            errors.append(detail)
            if attempt < BROWSER_RETRIES:
                print(
                    f"    [BROWSER] {label} gagal pada percobaan "
                    f"{attempt}/{BROWSER_RETRIES}: {detail}. "
                    "Membuat sesi Chrome baru..."
                )
                time.sleep(attempt)
        finally:
            if driver is not None:
                try:
                    driver.quit()
                except Exception:
                    pass

    raise RuntimeError(
        f"{label} gagal setelah {BROWSER_RETRIES} sesi Chrome: "
        + " | ".join(errors)
    )


def render_page(url, wait_seconds=5, select_year=None):
    """
    Render halaman dengan Chrome headless, return HTML hasil render.
    Dipakai untuk halaman SPA/dashboard yang butuh JavaScript.
    Sesi Chrome dibuat ulang jika renderer menutup koneksi.
    """
    def operation(driver):
        driver.set_page_load_timeout(75)
        _safe_get(driver, url)
        time.sleep(wait_seconds)

        if select_year is not None:
            _select_year_in_browser(
                driver,
                url,
                select_year,
                wait_seconds=min(wait_seconds, 4),
            )

        return driver.page_source or ""

    return _run_with_chrome(operation, "Render halaman")


def _is_supported_network_response(resource_type, content_type, response_url):
    resource_type = str(resource_type or "").lower()
    content_type = str(content_type or "").lower()
    response_url = str(response_url or "").lower()

    if resource_type not in {"fetch", "xhr"}:
        return False

    supported_types = (
        "json",
        "javascript",
        "pdf",
        "image/png",
        "image/jpeg",
        "image/tiff",
        "text/x-component",
        "text/csv",
        "application/csv",
        "spreadsheetml",
        "application/vnd.ms-excel",
    )
    if any(marker in content_type for marker in supported_types):
        return True

    # Server Action tertentu mengirim text/plain; batasi ke endpoint tabel BPS.
    if (
        "text/plain" in content_type
        and "bps.go.id" in response_url
        and "statistics-table" in response_url
    ):
        return True

    # File ekspor kadang menggunakan application/octet-stream.
    if (
        "octet-stream" in content_type
        and any(ext in response_url for ext in (".csv", ".xlsx", ".xls"))
    ):
        return True

    return False


def _capture_network_responses(driver, entries):
    responses = []
    seen_request_ids = set()

    for entry in entries:
        try:
            message = json.loads(entry["message"])["message"]
            if message.get("method") != "Network.responseReceived":
                continue

            params = message.get("params", {})
            response = params.get("response", {})
            resource_type = params.get("type", "")
            content_type = response.get("mimeType", "").lower()
            response_url = response.get("url", "")

            if not _is_supported_network_response(
                resource_type,
                content_type,
                response_url,
            ):
                continue

            request_id = params.get("requestId")
            if not request_id or request_id in seen_request_ids:
                continue

            body = driver.execute_cdp_cmd(
                "Network.getResponseBody",
                {"requestId": request_id},
            )
            raw_body = body.get("body", "")
            if body.get("base64Encoded"):
                raw_content = base64.b64decode(raw_body)
            else:
                raw_content = raw_body.encode("utf-8")

            if not raw_content:
                continue

            seen_request_ids.add(request_id)
            responses.append(
                (response_url, raw_content, content_type)
            )
        except Exception:
            # Be tolerant of browser-internal responses that disappear
            # before Network.getResponseBody is called.
            continue

    return responses


def _table_page_state(driver):
    return driver.execute_script(
        """
        const tables = Array.from(document.querySelectorAll('table'))
          .filter(item => item.tBodies && item.tBodies.length);
        const table = tables.reduce((best, item) =>
          !best || item.tBodies[0].rows.length > best.tBodies[0].rows.length
            ? item : best, null);
        if (!table) return null;

        const rows = Array.from(table.tBodies[0].rows)
          .map(row => row.outerHTML);
        const report = Array.from(
          document.querySelectorAll('nav, [role="navigation"]')
        )
          .map(element => element.innerText || '')
          .find(text => /(?:showing|menampilkan)\\s+\\d+/i.test(text)) || '';

        return {
          rows,
          report,
          table_index: Array.from(document.querySelectorAll('table'))
            .indexOf(table)
        };
        """
    )


def _wait_for_table_ready(driver):
    def is_ready(active_driver):
        state = _table_page_state(active_driver)
        return bool(
            state
            and (
                len(state.get("rows") or ()) > 1
                or state.get("report")
            )
        )

    try:
        WebDriverWait(driver, TABLE_READY_TIMEOUT).until(is_ready)
    except TimeoutException:
        print(
            "    [BROWSER] Tabel belum siap setelah "
            f"{TABLE_READY_TIMEOUT} detik; lanjutkan dengan isi yang tersedia."
        )


def _normalize_filter_text(value):
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


def _select_labeled_filter(driver, field_label, target_value):
    label_key = _normalize_filter_text(field_label)
    target_key = _normalize_filter_text(target_value)
    control = None

    for candidate in driver.find_elements(
        By.CSS_SELECTOR,
        "[role='combobox']",
    ):
        if candidate.tag_name.lower() not in {"span", "button"}:
            continue

        contexts = driver.execute_script(
            """
            let node = arguments[0];
            const contexts = [];
            for (let i = 0; node && i < 4; i++, node = node.parentElement) {
              contexts.push((node.innerText || '').trim());
            }
            return contexts;
            """,
            candidate,
        )
        if any(
            _normalize_filter_text(
                next(
                    (
                        line.strip()
                        for line in str(context or "").splitlines()
                        if line.strip()
                    ),
                    "",
                )
            ) == label_key
            for context in contexts or []
        ):
            control = candidate
            break

    if control is None:
        return None

    current_value = control.get_attribute("aria-label") or control.text
    if _normalize_filter_text(current_value) == target_key:
        return "already_selected"

    before_state = _table_page_state(driver) or {}
    before_rows = tuple(before_state.get("rows") or ())
    _click_safely(driver, control)

    def find_target_option(active_driver):
        return next(
            (
                option
                for option in active_driver.find_elements(
                    By.CSS_SELECTOR,
                    "[role='option']",
                )
                if option.is_displayed()
                and _normalize_filter_text(option.text) == target_key
            ),
            False,
        )

    try:
        option = WebDriverWait(driver, 8).until(find_target_option)
    except TimeoutException:
        visible_options = [
            option
            for option in driver.find_elements(
                By.CSS_SELECTOR,
                "[role='option']",
            )
            if option.is_displayed()
        ]
        if visible_options:
            print(
                f"    [BROWSER] Opsi {target_value!r} tidak ditemukan "
                f"pada dropdown {field_label}."
            )
            return "option_not_found"

        print(
            f"    [BROWSER] Dropdown {field_label} tidak menampilkan opsi."
        )
        return "options_unavailable"

    _click_safely(driver, option)
    WebDriverWait(driver, 8).until(
        lambda _active_driver: _normalize_filter_text(
            control.get_attribute("aria-label") or control.text
        ) == target_key
    )
    try:
        WebDriverWait(driver, 8).until(
            lambda active_driver: tuple(
                (_table_page_state(active_driver) or {}).get("rows") or ()
            ) != before_rows
        )
    except TimeoutException:
        print(
            f"    [BROWSER] Dropdown {field_label} berubah, "
            "tetapi isi tabel tidak berubah."
        )
        return "table_unchanged"

    return "selected"


def _next_table_page_button(driver):
    next_labels = {
        "next",
        "next page",
        "selanjutnya",
        "berikutnya",
        "halaman berikutnya",
    }

    for element in driver.find_elements(
        By.CSS_SELECTOR,
        "button, a, [role='button']",
    ):
        if not element.is_displayed():
            continue

        labels = {
            str(value or "").strip().lower()
            for value in (
                element.get_attribute("aria-label"),
                element.get_attribute("title"),
                element.text,
            )
        }
        classes = str(element.get_attribute("class") or "").lower()

        if labels.intersection(next_labels) or "p-paginator-next" in classes:
            disabled = (
                element.get_attribute("disabled") is not None
                or str(element.get_attribute("aria-disabled") or "").lower()
                == "true"
                or str(element.get_attribute("data-p-disabled") or "").lower()
                == "true"
                or "p-disabled" in classes
            )
            return None if disabled else element

    return None


def _paginate_table_rows(driver):
    """Collect rows from a standard paginated HTML table before extraction."""
    state = _table_page_state(driver)
    if not state or not state.get("rows"):
        return False, 0, False

    rows = list(state["rows"])
    report = str(state.get("report") or "")
    match = re.search(
        r"(?:showing|menampilkan)\s+(\d+)\s+(?:to|hingga)\s+"
        r"(\d+)\s+(?:of|dari)\s+(\d+)",
        report,
        re.IGNORECASE,
    )
    expected_pages = None
    expected_rows = None
    if match:
        start, end, expected_rows = map(int, match.groups())
        page_size = max(end - start + 1, 1)
        expected_pages = math.ceil(expected_rows / page_size)

    if expected_pages is None and len(rows) <= 1:
        print(
            "    [BROWSER] Pagination dilewati: tabel hanya memiliki "
            "satu baris dan tidak menampilkan jumlah halaman."
        )
        return True, 1, False

    page_limit = min(expected_pages or MAX_TABLE_PAGES, MAX_TABLE_PAGES)
    pages_collected = 1
    seen_pages = {tuple(rows)}
    reached_end = False
    table_index = state.get("table_index", 0)

    while pages_collected < page_limit:
        next_button = _next_table_page_button(driver)
        if next_button is None:
            reached_end = True
            break

        current_state = _table_page_state(driver)
        current_rows = tuple(current_state.get("rows") or ())
        next_state = None
        for attempt in range(2):
            if attempt:
                next_state = _table_page_state(driver)
                if tuple((next_state or {}).get("rows") or ()) != current_rows:
                    break

                next_button = _next_table_page_button(driver)
                if next_button is None:
                    break

            try:
                next_button.click()
            except WebDriverException:
                driver.execute_script("arguments[0].click();", next_button)

            try:
                WebDriverWait(driver, 10).until(
                    lambda active_driver: tuple(
                        (_table_page_state(active_driver) or {}).get("rows") or ()
                    ) != current_rows
                )
            except TimeoutException:
                if attempt == 0:
                    continue
                print(
                    "    [BROWSER] Pagination tabel berhenti: "
                    "halaman berikutnya tidak memuat baris baru."
                )

            next_state = _table_page_state(driver)
            break

        next_rows = tuple((next_state or {}).get("rows") or ())
        if next_rows == current_rows:
            break
        if not next_rows or next_rows in seen_pages:
            break

        seen_pages.add(next_rows)
        rows.extend(next_rows)
        pages_collected += 1

    if pages_collected > 1:
        driver.execute_script(
            """
            const table = document.querySelectorAll('table')[arguments[1]];
            if (table) table.tBodies[0].innerHTML = arguments[0];
            """,
            "".join(rows),
            table_index,
        )

    if expected_pages and pages_collected < expected_pages:
        print(
            f"    [BROWSER] Pagination tabel belum lengkap: "
            f"{pages_collected}/{expected_pages} halaman."
        )
    elif expected_pages and expected_pages > MAX_TABLE_PAGES:
        print(
            f"    [BROWSER] Pagination tabel dibatasi ke "
            f"{MAX_TABLE_PAGES} halaman."
        )

    print(
        f"    [BROWSER] Baris tabel dikumpulkan: "
        f"{len(rows)} dari {expected_rows or '?'} "
        f"({pages_collected} halaman)."
    )
    pagination_complete = (
        pages_collected >= expected_pages
        if expected_pages is not None
        else reached_end
    )
    return True, pages_collected, pagination_complete


def render_page_capture_network(
    url,
    wait_seconds=5,
    select_year=None,
    paginate_tables=False,
    select_province=None,
):
    """
    Render halaman dan tangkap respons fetch/XHR, termasuk Next.js Flight
    (text/x-component). select_year memicu permintaan data untuk tahun target.
    """
    def operation(driver):
        driver.execute_cdp_cmd("Network.enable", {})
        driver.set_page_load_timeout(75)

        initial_url = (
            _remove_year_param(url)
            if select_year is not None
            else url
        )
        _safe_get(driver, initial_url)
        time.sleep(min(wait_seconds, 2))
        if paginate_tables:
            _wait_for_table_ready(driver)

        try:
            initial_entries = driver.get_log("performance")
        except Exception:
            initial_entries = []

        selection_method = "not_requested"
        province_selection_method = "not_requested"
        if select_province:
            province_selection_method = (
                _select_labeled_filter(
                    driver,
                    "Provinsi",
                    select_province,
                )
                or "not_found"
            )

        if select_year is not None:
            primevue_method = _select_labeled_filter(
                driver,
                "Tahun",
                select_year,
            )
            if primevue_method is not None:
                selection_method = primevue_method
            elif (
                _has_year_control(driver, select_year)
                or url != initial_url
            ):
                selection_method = _select_year_in_browser(
                    driver,
                    url,
                    select_year,
                    wait_seconds=min(wait_seconds, 4),
                )
            else:
                selection_method = "not_found"

        if paginate_tables:
            _wait_for_table_ready(driver)

        has_table, table_pages, pagination_complete = (
            _paginate_table_rows(driver)
            if paginate_tables
            else (False, 0, False)
        )
        time.sleep(wait_seconds)

        try:
            later_entries = driver.get_log("performance")
        except Exception:
            later_entries = []

        network_responses = _capture_network_responses(
            driver,
            list(initial_entries) + list(later_entries),
        )

        screenshot = b""
        if not has_table:
            try:
                screenshot_data = driver.execute_cdp_cmd(
                    "Page.captureScreenshot",
                    {
                        "format": "png",
                        "captureBeyondViewport": True,
                    },
                )
                screenshot = base64.b64decode(screenshot_data["data"])
            except Exception:
                try:
                    screenshot = driver.get_screenshot_as_png()
                except Exception:
                    screenshot = b""

        rendered_html = driver.page_source or ""
        print(
            f"    [BROWSER] Network capture: "
            f"{len(network_responses)} respons; "
            f"year={select_year or '-'}; "
            f"selection={selection_method}; "
            f"province={select_province or '-'} "
            f"({province_selection_method})"
        )
        return (
            rendered_html,
            network_responses,
            screenshot,
            table_pages,
            pagination_complete,
        )

    return _run_with_chrome(operation, "Render dan capture network")


def extract_browser(
    url,
    instruction,
    tahun,
    decimal=None,
    thousands=None,
    select_year=None,
):
    try:
        html = render_page(url, select_year=select_year)
    except Exception as error:
        return ExtractionResult(
            status="NEED_PARSER",
            source_type="browser",
            message=(
                "Chrome/browser gagal merender halaman: "
                f"{error.__class__.__name__}: "
                f"{str(error).splitlines()[0][:180]}"
            ),
            evidence=["browser_render_failed=true"],
        )

    try:
        read_html_options = {}
        if decimal is not None:
            read_html_options["decimal"] = decimal
        if thousands is not None:
            read_html_options["thousands"] = thousands
        frames = read_html_dataframes(
            html,
            **read_html_options,
        )
    except Exception:
        frames = []

    result = extract_from_dataframes(
        frames,
        instruction,
        tahun,
        source_type="browser",
    )

    if result.status == "SUCCESS":
        return result

    return ExtractionResult(
        status="NEED_PARSER",
        source_type="browser",
        message=(
            "Browser berhasil merender halaman, tetapi tabel HTML "
            "tidak cocok dengan metrik/tahun/wilayah yang diminta."
        ),
        evidence=[f"html_tables={len(frames)}"],
    )
