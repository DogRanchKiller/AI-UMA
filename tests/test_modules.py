from pathlib import Path

from ashare import live, viz, web


def test_online_shell():
    nav = web.NAV_SCRIPT.strip()
    assert nav.startswith('(() => {')
    assert nav.endswith('})();')
    assert 'https://' not in web.NAV_SCRIPT + web.CSS + viz.CSS + live.CSS
    assert live.SCRIPT.count('fetch(') == 2


def test_settlement_entry_points():
    from ashare.daily import Skip, _write_csv, _write_text, log

    assert callable(web.paper_page)
    assert all(callable(f) for f in (_write_csv, _write_text, log))
    assert issubclass(Skip, Exception)


def test_module_guide_covers_sources():
    package = Path(web.__file__).parent
    guide = (package.parent / 'docs' / '模块.md').read_text(encoding='utf-8')
    headings = set(guide.splitlines())
    for path in [*package.glob('*.py'), *(package / 'assets').iterdir()]:
        if path.is_file():
            assert f'## `{path.relative_to(package).as_posix()}`' in headings
