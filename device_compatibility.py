"""Conservative device/app requirements; eligibility is never a test pass."""
from __future__ import annotations

import re

LIFE360_REQUIREMENTS_URL = (
    'https://support.life360.com/hc/en-us/articles/'
    '23053708235159-Life360-Compatible-Devices-and-Device-OS-Requirements'
)
REVIEWED_ON = '2026-11-08'


def life360_requirements(platform, version, form_factor='unknown', *, beta=False,
                         google_services=None):
    """Describe published requirements, not whether simulated GPS is accepted."""
    result = {'app': 'Life360', 'source': LIFE360_REQUIREMENTS_URL,
              'reviewedOn': REVIEWED_ON, 'status': 'unknown',
              'verifiedWithKareless': False,
              'simulationAcceptanceVerified': False}
    if form_factor in ('tablet', 'desktop', 'tv', 'watch') or platform in (
            'windows', 'macos', 'linux'):
        result.update(status='unsupported-by-Life360',
                      reason='Life360 does not list this device category as supported.')
    elif beta is True or (isinstance(version, str) and
                         re.search(r'beta|preview|canary', version, re.I)):
        result.update(status='unsupported-by-Life360',
                      reason='Life360 does not support beta operating systems.')
    elif platform not in ('ios', 'android') or form_factor != 'phone':
        result['reason'] = 'Confirm the phone platform, form factor and OS version.'
    elif platform == 'android' and google_services is False:
        result.update(status='unsupported-by-Life360',
                      reason='Life360 requires access to Google Services on Android.')
    else:
        match = re.fullmatch(r'([0-9]{1,3})(?:\.[0-9]{1,3}){0,3}',
                             version.strip() if isinstance(version, str) else '')
        if not match:
            result['reason'] = 'The OS version was not confirmed.'
        elif int(match[1]) < (18 if platform == 'ios' else 10):
            result.update(status='unsupported-by-Life360',
                          reason='Life360 requires iOS 18+ or Android 10+.')
        else:
            result.update(status='meets-published-requirements',
                          reason='Published device/OS requirements are met; '
                                 'Kareless and app behavior still need real-device testing.')
    return result


def platform_catalog():
    return {
        'appleMobile': {'families': ['iPhone', 'iPad'],
                        'locationAdapter': 'implemented-device-acceptance-pending'},
        'android': {'families': ['Android phone', 'Android tablet'],
                    'discovery': 'implemented', 'readOnlyDiagnostics': 'implemented',
                    'locationControl': 'not-enabled', 'restorationVerified': False},
        'desktop': {'hosts': ['Windows', 'macOS', 'Linux'],
                    'routePlanning': 'implemented',
                    'hostSystemLocationControl': 'not-implemented'},
        'universalCompatibilityVerified': False,
        'life360SimulationVerified': False,
    }
