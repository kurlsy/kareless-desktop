"""Crash-resistant acknowledgements for at-least-once Cloud command delivery.

Records a completed command before network ACK. If ACK times out and the cloud
re-leases the same command, the agent retries the ACK without moving the device
again. A process crash between physical device action and receipt write remains
an unavoidable ambiguity; commands must remain idempotent wherever possible.
"""
from __future__ import annotations
import json
import os
from pathlib import Path
import tempfile
import threading
import time


class ReceiptStore:
    def __init__(self,path,max_count=400):
        self.path=Path(path)
        self.max_count=max_count
        self.lock=threading.RLock()
        self._records={}
        try:
            data=json.loads(self.path.read_text('utf-8'))
            if isinstance(data,dict):
                self._records={str(k):v for k,v in data.items() if isinstance(v,dict) and isinstance(v.get('ok'),bool) and isinstance(v.get('message'),str)}
        except (ValueError,OSError):pass

    def get(self,command_id):
        with self.lock:return dict(self._records[command_id]) if command_id in self._records else None

    def save(self,command_id,ok,message):
        if not command_id or len(str(command_id))>120:raise ValueError('Invalid command identifier')
        with self.lock:
            self._records[str(command_id)]={'ok':bool(ok),'message':str(message)[:280],'at':time.time()}
            if len(self._records)>self.max_count:
                ordered=sorted(self._records.items(),key=lambda kv:kv[1].get('at',0))
                self._records=dict(ordered[-self.max_count:])
            self.path.parent.mkdir(exist_ok=True,parents=True)
            fd,tmp=tempfile.mkstemp(prefix='.receipts-',suffix='.tmp',dir=self.path.parent)
            try:
                with os.fdopen(fd,'w',encoding='utf-8') as f:
                    json.dump(self._records,f,separators=(',',':'))
                    f.flush();os.fsync(f.fileno())
                os.chmod(tmp,0o600)
                os.replace(tmp,self.path)
            finally:
                if os.path.exists(tmp):os.unlink(tmp)
