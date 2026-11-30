"""Package a built Kareless Windows app for Microsoft Store certification."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile
from xml.sax.saxutils import escape, quoteattr

from PIL import Image, ImageOps


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', type=Path, required=True)
    parser.add_argument('--makeappx', type=Path, required=True)
    parser.add_argument('--identity-name', required=True, help='Package identity name from Partner Center')
    parser.add_argument('--publisher', required=True, help='Package publisher from Partner Center')
    parser.add_argument('--publisher-name', required=True, help='Publisher display name from Partner Center')
    parser.add_argument('--out', type=Path, required=True)
    options = parser.parse_args()

    app = options.app.resolve(strict=True)
    out = options.out.resolve()
    if out.suffix.lower() != '.msix' or out.exists():
        parser.error('--out must identify a new .msix file')
    if out.is_relative_to(app):
        parser.error('--out must be outside the app payload')
    if not re.fullmatch(r'[a-zA-Z0-9.-]{3,50}', options.identity_name):
        parser.error('Invalid Partner Center package identity name')
    if not options.publisher.strip() or not options.publisher_name.strip():
        parser.error('Partner Center publisher details are required')

    marker = json.loads((app / 'release.json').read_text(encoding='utf-8-sig'))
    if marker.get('product') != 'Kareless' or marker.get('platform') != 'windows-x64':
        parser.error('The payload is not a built Kareless Windows x64 app')
    parts = str(marker.get('version', '')).split('.')
    if len(parts) != 3 or any(not re.fullmatch(r'0|[1-9][0-9]{0,4}', value) for value in parts):
        parser.error('The desktop version is incompatible with MSIX')
    if any(int(value) > 65535 for value in parts) or int(parts[0]) == 0:
        parser.error('The desktop version is outside the MSIX range')
    if not (app / 'Kareless.exe').is_file() or not (app / 'KarelessDeviceCLI' / 'KarelessDeviceCLI.exe').is_file():
        parser.error('The main executable or companion device executable is missing')

    with tempfile.TemporaryDirectory(prefix='kareless-msix-') as temp:
        staging = Path(temp)
        manifest = staging / 'AppxManifest.xml'
        manifest.write_text(fr'''<?xml version="1.0" encoding="utf-8"?>
<Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10"
         xmlns:uap="http://schemas.microsoft.com/appx/manifest/uap/windows10"
         xmlns:rescap="http://schemas.microsoft.com/appx/manifest/foundation/windows10/restrictedcapabilities"
         IgnorableNamespaces="uap rescap">
  <Identity Name={quoteattr(options.identity_name)} Publisher={quoteattr(options.publisher)}
            Version="{'.'.join(parts)}.0" ProcessorArchitecture="x64"/>
  <Properties>
    <DisplayName>Kareless</DisplayName>
    <PublisherDisplayName>{escape(options.publisher_name)}</PublisherDisplayName>
    <Logo>Assets\StoreLogo.png</Logo>
  </Properties>
  <Dependencies>
    <TargetDeviceFamily Name="Windows.Desktop" MinVersion="10.0.17763.0" MaxVersionTested="10.0.26100.0"/>
  </Dependencies>
  <Resources><Resource Language="en-us"/></Resources>
  <Applications>
    <Application Id="Kareless" Executable="Kareless.exe" EntryPoint="Windows.FullTrustApplication">
      <uap:VisualElements DisplayName="Kareless" Description="Kareless desktop location tools"
                          BackgroundColor="transparent" Square150x150Logo="Assets\Square150x150Logo.png"
                          Square44x44Logo="Assets\Square44x44Logo.png"/>
    </Application>
  </Applications>
  <Capabilities><rescap:Capability Name="runFullTrust"/></Capabilities>
</Package>
''', encoding='utf-8')
        files = [(manifest, 'AppxManifest.xml')]
        with Image.open(Path(__file__).resolve().parents[1] / 'assets' / 'kareless.png') as original:
            logo = original.convert('RGBA')
            for name, size in [('StoreLogo', 50), ('Square150x150Logo', 150), ('Square44x44Logo', 44)]:
                path = staging / f'{name}.png'
                ImageOps.pad(logo, (size, size), Image.Resampling.LANCZOS, color=(0, 0, 0, 0)).save(path)
                files.append((path, f'Assets\\{path.name}'))
        for path in sorted(app.rglob('*')):
            if path.is_symlink() or path.is_junction():
                parser.error('App payload contains a symlink or junction')
            if path.is_file():
                files.append((path, str(path.relative_to(app))))
        mapping = staging / 'mapping.txt'
        mapping.write_text('[Files]\n' + ''.join(f'"{path}" "{name}"\n' for path, name in files), encoding='utf-8-sig')
        out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([str(options.makeappx.resolve(strict=True)), 'pack', '/f', str(mapping), '/p', str(out)], check=True)


if __name__ == '__main__':
    main()
