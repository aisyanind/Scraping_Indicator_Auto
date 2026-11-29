import ast
from pathlib import Path


def test_router_calls_normalizer_with_supported_keyword_arguments():
    project_root = Path(__file__).resolve().parents[1]
    router_path = project_root / 'engine' / 'router.py'
    normalizer_path = project_root / 'sources' / 'bps_normalizer.py'

    router_tree = ast.parse(router_path.read_text(encoding='utf-8'))
    normalizer_tree = ast.parse(normalizer_path.read_text(encoding='utf-8'))

    normalizer_def = next(
        node for node in normalizer_tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == 'normalize_dynamic_data'
    )
    supported = {arg.arg for arg in normalizer_def.args.args}

    calls = [
        node for node in ast.walk(router_tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == 'normalize_dynamic_data'
    ]
    assert calls, 'router.py must call normalize_dynamic_data'

    for call in calls:
        passed = {keyword.arg for keyword in call.keywords if keyword.arg}
        unsupported = passed - supported
        assert not unsupported, (
            f'Unsupported normalizer keyword arguments: {sorted(unsupported)}'
        )
