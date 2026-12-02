from engine.instructions import parse_instruction
from extractors import browser


def test_paginated_table_retries_a_page_that_does_not_load(monkeypatch):
    class Button:
        def __init__(self, driver):
            self.driver = driver

        def click(self):
            self.driver.clicks += 1
            if self.driver.clicks == 2:
                self.driver.page = 2

    class Driver:
        page = 1
        clicks = 0

        def execute_script(self, *_args):
            return None

    class Wait:
        def __init__(self, driver, _timeout):
            self.driver = driver

        def until(self, condition):
            wait_calls["count"] += 1
            if wait_calls["count"] == 1:
                raise browser.TimeoutException()
            assert condition(self.driver)

    driver = Driver()
    button = Button(driver)
    wait_calls = {"count": 0}

    monkeypatch.setattr(
        browser,
        "_table_page_state",
        lambda active: {
            "rows": [f"<tr><td>{active.page}</td></tr>"],
            "report": "Showing 1 to 1 of 2 entries",
        },
    )
    monkeypatch.setattr(
        browser,
        "_next_table_page_button",
        lambda active: button if active.page == 1 else None,
    )
    monkeypatch.setattr(browser, "WebDriverWait", Wait)

    assert browser._paginate_table_rows(driver) == (True, 2, True)


def test_extract_browser_parses_bps_comma_decimal(monkeypatch):
    monkeypatch.setattr(
        browser,
        "render_page",
        lambda _url, **_kwargs: """
        <table>
          <tr><th>Provinsi</th>
              <th>Indeks Demokrasi Indonesia 2025</th></tr>
          <tr><td>KALIMANTAN SELATAN</td><td>81,23</td></tr>
        </table>
        """,
    )
    instruction = parse_instruction(
        "Indeks Demokrasi Indonesia (IDI)",
        default_wilayah="Prov. Kalimantan Selatan",
    )

    result = browser.extract_browser(
        "https://kalsel.bps.go.id/id/statistics-table/2/table/idi.html",
        instruction,
        2025,
        decimal=",",
        thousands=".",
        select_year=2025,
    )

    assert result.status == "SUCCESS"
    assert result.value == 81.23


def test_primevue_labeled_filter_selects_requested_option(monkeypatch):
    class Control:
        tag_name = "span"

        def __init__(self, label, value):
            self.label = label
            self.value = value
            self.contexts = [value, f"{label}\n{value}"]

        @property
        def text(self):
            return self.value

        def get_attribute(self, name):
            return self.value if name == "aria-label" else None

        def click(self):
            driver.open_dropdown = self.label
            driver.options_available = False

    class Option:
        def __init__(self, label, value):
            self.label = label
            self.text = value

        def is_displayed(self):
            return True

        def click(self):
            controls[self.label].value = self.text
            driver.open_dropdown = None

    class Driver:
        open_dropdown = None
        options_available = False

        def execute_script(self, _script, candidate):
            return candidate.contexts

        def find_elements(self, _by, selector):
            if selector == "[role='combobox']":
                return list(controls.values())
            if (
                selector == "[role='option']"
                and self.open_dropdown
                and self.options_available
            ):
                label = self.open_dropdown
                return [Option(label, values[label])]
            return []

    class ImmediateWait:
        def __init__(self, _driver, _timeout):
            pass

        def until(self, condition):
            result = condition(driver)
            if not result:
                driver.options_available = True
                result = condition(driver)
            if not result:
                raise browser.TimeoutException()
            return result

    controls = {
        "Provinsi": Control("Provinsi", "Nasional"),
        "Tahun": Control("Tahun", "2025"),
    }
    values = {
        "Provinsi": "Kalimantan Selatan",
        "Tahun": "2024",
    }
    driver = Driver()
    monkeypatch.setattr(browser, "WebDriverWait", ImmediateWait)
    monkeypatch.setattr(
        browser,
        "_table_page_state",
        lambda _driver: {
            "rows": tuple(
                (label, control.value)
                for label, control in controls.items()
            )
        },
    )

    assert browser._select_labeled_filter(
        driver,
        "Provinsi",
        "Kalimantan Selatan",
    ) == "selected"
    assert browser._select_labeled_filter(
        driver,
        "Tahun",
        "2024",
    ) == "selected"

    assert controls["Provinsi"].value == "Kalimantan Selatan"
    assert controls["Tahun"].value == "2024"


def test_render_capture_selects_filters_before_table_pagination(monkeypatch):
    class Driver:
        page_source = "<table></table>"

        def execute_cdp_cmd(self, *_args):
            return None

        def set_page_load_timeout(self, _timeout):
            return None

        def get_log(self, _name):
            return []

    driver = Driver()
    calls = []

    monkeypatch.setattr(
        browser,
        "_run_with_chrome",
        lambda operation, _label: operation(driver),
    )
    monkeypatch.setattr(browser, "_safe_get", lambda *_args: None)
    monkeypatch.setattr(browser.time, "sleep", lambda *_args: None)
    monkeypatch.setattr(
        browser,
        "_wait_for_table_ready",
        lambda _driver: calls.append("wait"),
    )
    monkeypatch.setattr(
        browser,
        "_select_labeled_filter",
        lambda _driver, label, value: (
            calls.append((label, value)) or "selected"
        ),
    )
    monkeypatch.setattr(
        browser,
        "_paginate_table_rows",
        lambda _driver: (True, 1, True),
    )
    monkeypatch.setattr(
        browser,
        "_capture_network_responses",
        lambda *_args: [],
    )

    result = browser.render_page_capture_network(
        "https://example.test/data",
        wait_seconds=0,
        select_year=2024,
        select_province="Kalimantan Selatan",
        paginate_tables=True,
    )

    assert calls == [
        "wait",
        ("Provinsi", "Kalimantan Selatan"),
        ("Tahun", 2024),
        "wait",
    ]
    assert result[3:] == (1, True)
