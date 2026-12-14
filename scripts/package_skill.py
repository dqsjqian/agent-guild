"""Build the same allowlisted payload on all OSes, without shell/zip dependencies."""
import argparse
import ast
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent.parent


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validate_header(body, manifest):
    fields = {}
    front = body.split('---\n', 2)
    require(len(front) == 3 and not front[0], 'Missing frontmatter')
    key = ''
    for line in front[1].splitlines():
        if line.startswith('  ') and key:
            fields[key] += line.strip()
        else:
            key, sep, value = line.partition(':')
            require(sep and key not in fields, 'Invalid field: ' + key)
            fields[key] = value.strip().strip('"') if value.strip() != '|' else ''
    for key in ('name', 'slug', 'displayName', 'display_name', 'display_name_en', 'description',
                'description_en', 'description_zh', 'author', 'version', 'protocol_version'):
        require(fields.get(key), 'Missing: ' + key)
    require(fields['name'] == fields['slug'] == manifest['name'] == 'agent-guild', 'Name mismatch')
    version = fields['version']
    require(re.fullmatch(r'\d+\.\d+\.\d+', version) and version == manifest['skill_version']
            and fields['protocol_version'] == manifest['protocol_version'], 'Version mismatch')
    require(max(len(v) for k, v in fields.items() if k.startswith('description')) <= 1024,
            'Description too long')
    require(len(body.encode()) <= 2560, 'Keep the runtime entry under 2.5 KiB')


def payload():
    manifest = json.loads((ROOT / 'manifest.json').read_text(encoding='utf-8'))
    scripts = set(manifest['scripts'].values())
    refs = {'references/' + name + '.md' for name in (
        'CAPABILITIES', 'CONVENTIONS', 'LEARNINGS', 'ONBOARDING', 'PORTABILITY', 'SECURITY', 'SPEC', 'dsh')}
    files = scripts | refs | {'SKILL.md', 'manifest.json', 'README.md', 'README_EN.md', 'LICENSE.md'}
    for name in sorted(files):
        require(name not in scripts or re.fullmatch(r'scripts/(ag(?:_[a-z]+)?\.py|install\.(sh|ps1))', name),
                'Unexpected script: ' + name)
        source = ROOT / ('LICENSE' if name == 'LICENSE.md' else name)
        require(not source.is_symlink() and not source.parent.is_symlink() and source.is_file(), name)
        text = source.read_text(encoding='utf-8')
        if name == 'SKILL.md':
            validate_header(text, manifest)
            require(set(re.findall(r'references/[\w.-]+\.md', text)) <= refs, 'Unresolved reference')
        if name.endswith('.py'):
            tree = ast.parse(text, name)
            for node in ast.walk(tree):
                modules = []
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    modules = [node.module or '']
                for mod in modules:
                    if mod.startswith('ag_'):
                        require('scripts/' + mod + '.py' in scripts, 'Missing module ' + mod)
        if name in ('scripts/install.ps1', 'scripts/install.sh'):
            require(manifest['skill_version'] in text, 'Installer version mismatch')
        yield 'agent-guild/' + name, text.encode('utf-8')


def archive():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_DEFLATED) as z:
        for name, data in payload():
            entry = zipfile.ZipInfo(name, (2025, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = (0o100755 if name.endswith(('/ag.py', '/install.sh')) else 0o100644) << 16
            z.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    require(buffer.tell() <= 3_000_000, 'Archive too large')
    with zipfile.ZipFile(buffer) as z:
        require(z.testzip() is None, 'Archive CRC failed')
    return buffer.getvalue()


def main():
    version = json.loads((ROOT / 'manifest.json').read_text(encoding='utf-8'))['skill_version']
    parser = argparse.ArgumentParser()
    parser.add_argument('out', type=Path, nargs='?', default=Path.home() / 'Downloads' / f'agent-guild-v{version}.zip')
    path = parser.parse_args().out.absolute()
    require(path.suffix == '.zip' and all(c not in path.name for c in '\r\n\\'), 'Expected .zip output')
    data = archive()
    checksum = hashlib.sha256(data).hexdigest() + '  ' + path.name + '\n'
    path.parent.mkdir(parents=True, exist_ok=True)
    sidecar = path.with_name(path.name + '.sha256')
    require(not any(p.is_symlink() or p.is_dir() for p in (path, sidecar)), 'Unsafe output')
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        staged = Path(temp)
        (staged / 'zip').write_bytes(data)
        (staged / 'sum').write_bytes(checksum.encode('utf-8'))
        os.replace(staged / 'zip', path)
        os.replace(staged / 'sum', sidecar)
    print(f'{len(data)} bytes: {path}\n{checksum}', end='')


if __name__ == '__main__':
    main()
