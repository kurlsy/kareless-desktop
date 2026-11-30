"""Redaction for shareable support reports.
Keeps locally stored user routes unchanged, but does not disclose precise GPS
coordinates, device IDs, tokens or authorization headers in exported reports.
"""
from __future__ import annotations
import json
import re

COORD_PAIR = re.compile(r'(?<![\w\d])[-+]?\d{1,2}\.\d{4,}\s*[,;/]\s*[-+]?\d{1,3}\.\d{4,}(?![\w\d])')
TOKEN = re.compile(r'(?i)\b(?:bearer\s+|token[:=]\s*|authorization[:=]\s*)([A-Za-z0-9_\-\.]{12,})')
IPV4 = re.compile(r'(?<![A-Za-z0-9_])(?:\d{1,3}\.){3}\d{1,3}(?![A-Za-z0-9_])')
UDID = re.compile(r'\b(?:[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16}|[0-9A-Fa-f]{40})\b')


def redact_text(value):
    result=COORD_PAIR.sub('[coordinates redacted]',str(value))
    result=TOKEN.sub('[credential redacted]',result)
    result=IPV4.sub('[IP address redacted]',result)
    return UDID.sub('[device ID redacted]',result)


def support_report(health,log,*,version,uptime,latest_error=''):
    health=json.loads(json.dumps(health))
    if health.get('target') is not None:health['target']='[coordinates redacted]'
    if health.get('device') is not None:health['device']='[device ID redacted]'
    health['lastError']=redact_text(health.get('lastError',''))
    events=health.pop('recentEvents',[])
    health['recentEvents']=[{k:(redact_text(v) if isinstance(v,str) else v) for k,v in e.items()}
                            for e in events if isinstance(e,dict)]
    messages=[{k:(redact_text(v) if isinstance(v,str) else v) for k,v in event.items()}
              for event in log if isinstance(event,dict)]
    return {'product':'Kareless','version':version,'uptimeSeconds':uptime,
            'connection':health,'lastError':redact_text(latest_error),
            'lastOperations':messages,'privacy':'Precise positions, device IDs and credentials are redacted.',
            'note':'The iPhone developer service acknowledges commands; this is not independent GPS verification.'}
