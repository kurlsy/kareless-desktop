"""Fail-closed release version and platform-marker checks for desktop CI.

App, source archive, launch audit and Windows launcher must all agree.
A GitHub v* tag must also match. CI artifacts are unsigned development builds.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = frozenset({'windows-x64', 'macos-arm64', 'macos-x64'})
VERSION_RE = re.compile(r'(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\Z')


def _python_version(path: Path, symbol: str) -> str:
    tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == symbol for t in node.targets):
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                return node.value.value
    raise ValueError(f'Cannot find a literal {symbol} version in {path.name}')


def checked_version(root: Path = ROOT, github_ref: str = '', *, scope: str = 'repository') -> str:
    """Never infer a version from a tag or silently bundle mixed versions."""
    sources = {
        'desktop': _python_version(root / 'update_check.py', 'CURRENT'),
        'source package': _python_version(root / 'scripts' / 'build_release.py', 'RELEASE'),
    }
    if scope not in ('repository','desktop'):
        raise ValueError('Unknown release validation scope')
    if scope == 'repository':
        sources['launch audit'] = _python_version(root / 'scripts' / 'launch_audit.py', 'VERSION')
    launcher = (root / 'native-launcher' / 'main.go').read_text(encoding='utf-8')
    match = re.search(r'^const version\s*=\s*"([^"]+)"\s*$', launcher, re.MULTILINE)
    if not match:
        raise ValueError('Native launcher is missing a literal release version')
    sources['native launcher'] = match.group(1)
    version = sources['desktop']
    if not VERSION_RE.fullmatch(version) or any(other != version for other in sources.values()):
        raise ValueError('Kareless release versions disagree: ' + ', '.join(
            f'{component}={value}' for component, value in sources.items()))
    if github_ref.startswith('refs/tags/') and github_ref != f'refs/tags/v{version}':
        raise ValueError(f'Refusing release tag {github_ref}: source version is v{version}')
    return version


def write_marker(root: Path, platform: str, destination: Path, *, github_ref: str = '', scope: str = 'repository') -> dict:
    if platform not in PLATFORMS:
        raise ValueError('Unsupported release platform')
    version = checked_version(root, github_ref,scope=scope)
    marker = {'product': 'Kareless', 'version': version, 'platform': platform}
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(marker, separators=(',', ':')) + '\n', encoding='utf-8')
    return marker


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='command', required=True)
    check_parser=subs.add_parser('check', help='Verify release versions and GitHub tag')
    print_parser=subs.add_parser('print', help='Print the canonical version')
    marker_parser = subs.add_parser('marker', help='Create platform-specific release.json (UTF-8, no BOM)')
    marker_parser.add_argument('--platform', required=True, choices=sorted(PLATFORMS))
    marker_parser.add_argument('--out', required=True, type=Path)
    for command in (check_parser,print_parser,marker_parser):
        command.add_argument('--scope',choices=('repository','desktop'),default='repository',
                             help='Desktop scope rebuilds the approved customer tree without the independent cloud audit')
    args = parser.parse_args(argv)
    ref = os.environ.get('GITHUB_REF', '')
    version = checked_version(ROOT, ref,scope=args.scope)
    if args.command == 'marker':
        write_marker(ROOT, args.platform, args.out, github_ref=ref,scope=args.scope)
        print('Wrote checked release marker:', args.out)
    else:
        if args.command == 'check' and os.environ.get('GITHUB_ENV'):
            with Path(os.environ['GITHUB_ENV']).open('a', encoding='utf-8') as target:
                target.write(f'KARELESS_BUILD_VERSION={version}\n')
        print(version)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
