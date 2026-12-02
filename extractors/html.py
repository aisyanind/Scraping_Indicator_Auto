from engine.tabular import extract_from_dataframes, read_html_dataframes


def extract_html(payload, instruction, tahun):
    html = payload.content.decode("utf-8", errors="replace")
    try:
        frames = read_html_dataframes(html)
    except Exception:
        frames = []

    return extract_from_dataframes(
        frames,
        instruction,
        tahun,
        source_type="html",
    )
