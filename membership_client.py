"""Kareless desktop authorization: website license keys and TLS-only decisions.

The hosted license endpoint (not a locally stored paid flag) authorizes commands.
GPS restoration remains available even when authorization is unavailable.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from datetime import datetime, timezone
import re
import secrets

from membership_storage import SecureCredentialStore, CredentialStoreError
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


class MembershipError(RuntimeError):
    pass


PUBLIC_LICENSE_ORIGIN = 'https://kurlus.app'
LICENSE_KEY_PATTERN = re.compile(r'KRL-(?:[A-HJ-NP-Z2-9]{5}-){3}[A-HJ-NP-Z2-9]{5}')
VAULT_KEY_PREFIX = 'kareless-license-v1:'


class _RejectRedirect(urllib.request.HTTPRedirectHandler):
    """License and pairing endpoints must never redirect bearer credentials."""
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


class MembershipClient:
    def __init__(self, data_dir):
        self.path=Path(data_dir)/'desktop-membership.json'  # only used by the existing vault's legacy migration
        self.lock=threading.RLock()
        public_build = bool(getattr(sys, 'frozen', False)) or os.getenv('KARELESS_PUBLIC_BUILD','false').lower()=='true'
        self.public_build = public_build
        # Customer-distributed builds require a live server entitlement by default.
        # Source developer builds may opt in without consuming production licenses.
        self.required=public_build or os.getenv('KARELESS_MEMBERSHIP_REQUIRED','false').lower()=='true'
        self.origin=os.getenv('KARELESS_LICENSE_URL',PUBLIC_LICENSE_ORIGIN if self.required else '').rstrip('/')
        # Distributed builds always use the reviewed website contract. Legacy
        # pairing is retained only for an explicitly configured source test.
        self.protocol='license-key' if public_build else os.getenv('KARELESS_MEMBERSHIP_PROTOCOL','license-key')
        self.install_path=Path(data_dir)/'desktop-install-id.json'
        self.device_id=''
        self.vault=SecureCredentialStore(data_dir,self.origin)
        self.storage_error=''
        self.token=''
        self.pair_token=''
        self.pair_code=''
        self._pair_generation=0
        self.last_check=0.0
        self.cached=None
        try:
            stored=self.vault.load() or ''
            if self.protocol=='license-key':
                if stored.startswith(VAULT_KEY_PREFIX) and LICENSE_KEY_PATTERN.fullmatch(stored[len(VAULT_KEY_PREFIX):]):
                    self.token=stored[len(VAULT_KEY_PREFIX):]
                elif stored:
                    self.storage_error='Activate a license from your current Kareless account; older membership credentials cannot be reused.'
            else:
                self.token=stored
        except CredentialStoreError as exc:
            self.storage_error=str(exc)

    def _device_id(self):
        """Random installation identifier, not a credential or hardware fingerprint."""
        with self.lock:
            if self.device_id:return self.device_id
            self.install_path.parent.mkdir(parents=True,exist_ok=True)
            if not self.install_path.exists():
                value=secrets.token_hex(32)
                try:
                    with self.install_path.open('x',encoding='utf8') as stream:
                        try:os.chmod(self.install_path,0o600)
                        except OSError:pass
                        stream.write(json.dumps({'version':1,'deviceId':value}))
                except FileExistsError:pass
            try:
                if self.install_path.is_symlink() or self.install_path.stat().st_size>1024:
                    raise ValueError('Invalid installation identifier file')
                value=json.loads(self.install_path.read_text('utf8'))
                identifier=value.get('deviceId') if isinstance(value,dict) and value.get('version')==1 else None
                if not isinstance(identifier,str) or not re.fullmatch(r'[a-f0-9]{64}',identifier):
                    raise ValueError('Invalid installation identifier')
            except (OSError,ValueError,TypeError) as exc:
                raise MembershipError('The installation identifier could not be loaded safely. Contact support before resetting it.') from exc
            self.device_id=identifier
            return identifier

    def _origin(self):
        # Environment variables are user-controlled. A packaged app must not
        # accept entitlement decisions from an arbitrary replacement service.
        # Source development keeps its explicit local/test-server override.
        if self.public_build and self.origin != PUBLIC_LICENSE_ORIGIN:
            raise MembershipError('Distributed Kareless builds require the official membership server')
        parts=urllib.parse.urlsplit(self.origin)
        if parts.username or parts.password or parts.query or parts.fragment or parts.path not in ('','/'):
            raise MembershipError('Invalid membership server URL')
        if parts.scheme!='https' and not (parts.scheme=='http' and parts.hostname in ('127.0.0.1','localhost')):
            raise MembershipError('Membership server must use HTTPS')
        if not parts.netloc: raise MembershipError('Membership server not configured')
        return f'{parts.scheme}://{parts.netloc}'

    def _request(self,method,path,body=None,headers=None):
        origin=self._origin()
        data=json.dumps(body).encode('utf8') if body is not None else None
        h={'Accept':'application/json'}
        if body is not None: h['Content-Type']='application/json'
        if headers:h.update(headers)
        req=urllib.request.Request(origin+path,method=method,data=data,headers=h)
        try:
            opener=urllib.request.build_opener(_RejectRedirect())
            with opener.open(req,timeout=8) as reply:
                raw=reply.read(16385)
                if len(raw)>16384:raise MembershipError('Invalid license response')
                obj=json.loads(raw)
                if not isinstance(obj,dict):raise MembershipError('Invalid license response')
                return obj
        except urllib.error.HTTPError as e:
            if e.code in (401,402,403,410):raise MembershipError('Membership expired or device approval required') from e
            raise MembershipError('Membership server temporarily unavailable') from e
        except (OSError,ValueError,TimeoutError) as e:
            raise MembershipError('Membership server could not be reached securely') from e

    @staticmethod
    def _validated_key_decision(response):
        if not isinstance(response,dict) or type(response.get('valid')) is not bool:
            raise MembershipError('Invalid membership authorization response')
        if response['valid'] is not True:
            return {'allowed':False,'source':'none','message':'Activate a verified account with an active subscription.'}
        tier=response.get('tier');status=response.get('status')
        limit=response.get('deviceLimit');used=response.get('devicesUsed')
        if (tier not in ('DRIFT','NOMAD','PHANTOM') or status not in ('active','trialing') or
                type(response.get('trialing')) is not bool or response['trialing']!=(status=='trialing') or
                type(limit) is not int or not 1<=limit<=1000 or type(used) is not int or not 1<=used<=limit):
            raise MembershipError('Incomplete membership authorization response')
        result=MembershipClient._validated_decision({
            'allowed':True,'source':'trial' if status=='trialing' else 'subscription',
            'expiresAt':response.get('expiresAt'),'tier':tier,'deviceLimit':limit,'devicesUsed':used,
        })
        result['required']=True
        return result

    def _validate_key(self,key):
        if not isinstance(key,str) or not LICENSE_KEY_PATTERN.fullmatch(key):
            raise MembershipError('Enter the license key shown in your Kareless account.')
        return self._validated_key_decision(self._request('POST','/api/license/validate',{
            'key':key,'deviceId':self._device_id(),'deviceName':'Kareless desktop','platform':sys.platform,
        }))

    def activate_license(self,key):
        if self.protocol!='license-key':
            raise MembershipError('This development configuration uses legacy browser pairing.')
        if not isinstance(key,str) or len(key)>80:
            raise MembershipError('Enter a valid Kareless license key.')
        key=key.strip().upper()
        if not LICENSE_KEY_PATTERN.fullmatch(key):
            raise MembershipError('Enter the license key shown in your Kareless account.')
        with self.lock:
            self._pair_generation+=1
            generation=self._pair_generation
            self.pair_code='';self.pair_token=''
        decision=self._validate_key(key)
        if decision.get('allowed') is not True:
            raise MembershipError(decision.get('message') or 'An active membership is required.')
        try:
            with self.lock:
                if self._pair_generation!=generation:
                    raise MembershipError('Desktop authorization changed; start again')
                # The versioned wrapper stays inside the OS vault. It is never
                # sent to the API or written to a plaintext JSON file.
                self.vault.store(VAULT_KEY_PREFIX+key)
                self.token=key;self.cached=decision;self.last_check=time.monotonic();self.storage_error=''
                self._pair_generation+=1
        except CredentialStoreError as exc:
            raise MembershipError(str(exc)) from exc
        return {'status':'approved','tier':decision['tier'],'expiresAt':decision['expiresAt'],
                'accountUrl':self._origin()+'/account'}

    def start_pair(self):
        if self.protocol=='license-key':
            return {'method':'license-key','url':self._origin()+'/account'}
        if self.protocol!='legacy':
            raise MembershipError('Unsupported membership protocol')
        # Starting over invalidates any pending poll immediately. A delayed
        # response from the old flow must never install a desktop credential.
        with self.lock:
            self._pair_generation+=1
            generation=self._pair_generation
            self.pair_code='';self.pair_token=''
        v=self._request('POST','/api/license/pair/start',{'label':'Kareless desktop'})
        if (not isinstance(v.get('deviceCode'),str) or
                not re.fullmatch(r'[A-F0-9]{10}',v['deviceCode']) or
                not isinstance(v.get('pollToken'),str) or
                not re.fullmatch(r'[A-Za-z0-9_-]{32,128}',v['pollToken']) or
                v.get('verificationUrl') != self._origin()+'/kareless/account' or
                type(v.get('expiresInSeconds')) is not int or
                not 0 < v['expiresInSeconds'] <= 600):
            raise MembershipError('Invalid desktop authorization response')
        with self.lock:
            if self._pair_generation!=generation:
                raise MembershipError('Desktop authorization changed; start again')
            self.pair_code=v['deviceCode'];self.pair_token=v['pollToken']
        return {'code':self.pair_code,'url':v['verificationUrl'],'expiresInSeconds':v.get('expiresInSeconds',600)}

    def poll_pair(self):
        if self.protocol!='legacy':
            raise MembershipError('Paste a license key from your Kareless account and choose Activate license.')
        with self.lock:
            p=self.pair_token;generation=self._pair_generation
        if not p:raise MembershipError('Start desktop pairing first')
        v=self._request('POST','/api/license/pair/poll',{}, {'X-Kareless-Pair-Token':p})
        status=v.get('status')
        if status not in ('pending','approved'):
            raise MembershipError('Invalid desktop authorization response')
        with self.lock:
            if self._pair_generation!=generation or self.pair_token!=p:
                raise MembershipError('Desktop authorization changed; start again')
        if status=='pending': return {'status':'pending'}
        raw=v.get('licenseToken')
        if not isinstance(raw,str) or not re.fullmatch(r'[A-Za-z0-9_-]{32,128}',raw):
            raise MembershipError('Incomplete license authorization')
        try:
            # Hold the same lock used by logout/start_pair through secure
            # storage and state publication. This prevents a delayed approval
            # from resurrecting access after the user invalidated the flow.
            with self.lock:
                if self._pair_generation!=generation or self.pair_token!=p:
                    raise MembershipError('Desktop authorization changed; start again')
                self.vault.store(raw)
                self.token=raw;self.pair_code='';self.pair_token='';self.cached=None;self.last_check=0;self.storage_error=''
                self._pair_generation+=1
        except CredentialStoreError as exc:
            # The pairing grant exists on the server; revoke it immediately if
            # the user's OS vault cannot persist it securely.
            try:
                self._request('POST','/api/license/logout',{}, {'Authorization':'Bearer '+raw})
            except MembershipError:
                pass
            raise MembershipError(str(exc)) from exc
        return {'status':'approved'}

    @staticmethod
    def _validated_decision(result):
        if not isinstance(result,dict) or type(result.get('allowed')) is not bool:
            raise MembershipError('Invalid membership authorization response')
        result=dict(result)
        if not result['allowed']:
            return result
        expiry=result.get('expiresAt')
        if (result.get('source') not in ('trial','subscription') or
                not isinstance(expiry,str) or not 1 <= len(expiry) <= 40):
            raise MembershipError('Incomplete membership authorization response')
        try:
            expires=datetime.fromisoformat(expiry.replace('Z','+00:00'))
            if expires.tzinfo is None or expires.utcoffset() is None:
                raise ValueError('Membership expiry must specify a timezone')
        except ValueError as exc:
            raise MembershipError('Invalid membership authorization expiry') from exc
        if expires <= datetime.now(timezone.utc):
            result.update(allowed=False,source='expired',message='Membership expired; refresh your account')
        return result

    def status(self,force=False):
        with self.lock:
            if not self.required:
                return {'allowed':True,'source':'development','required':False,'message':'Membership enforcement disabled in this build'}
            if not self.token:
                return {'allowed':False,'source':'none','required':True,'message':self.storage_error or 'Sign in to Kareless to continue'}
            if self.cached is not None and not force and time.monotonic()-self.last_check<60:
                # A cached positive decision must never outlive the actual
                # trial/paid-through time, even inside the 60-second cache.
                return self._validated_decision(self.cached)
            token=self.token
        try:
            if self.protocol=='license-key':
                result=self._validate_key(token)
            elif self.protocol=='legacy':
                result=self._validated_decision(self._request(
                    'GET','/api/license/status',headers={'Authorization':'Bearer '+token}))
            else:
                raise MembershipError('Unsupported membership protocol')
        except MembershipError as e:
            result={'allowed':False,'source':'offline','message':str(e)}
        result['required']=True
        with self.lock:
            # Logout or re-pairing can complete while the request is in flight.
            # Its old response must not authorize work or poison the new cache.
            if self.token != token:
                return {'allowed':False,'source':'changed','required':True,
                        'message':'Membership authorization changed; retry the action'}
            self.cached=result;self.last_check=time.monotonic()
        return dict(result)

    def require_access(self):
        result=self.status()
        if result.get('allowed') is not True:
            raise MembershipError(result.get('message') or 'Membership required. Sign in under Settings → Membership.')

    def interpret(self,prompt):
        if self.protocol=='license-key':
            raise MembershipError('Hosted AI is not available for this website integration. Use a supported local command or import a reviewed action plan.')
        self.require_access()
        with self.lock:token=self.token
        v=self._request('POST','/api/ai/interpret',{'prompt':prompt},
                        {'Authorization':'Bearer '+token})
        if not isinstance(v.get('intent'),dict):
            raise MembershipError('AI response did not contain a structured action')
        return v['intent']

    def logout(self):
        with self.lock: token=self.token
        if token and self.protocol=='legacy':
            try:self._request('POST','/api/license/logout',{}, {'Authorization':'Bearer '+token})
            except MembershipError: pass
        with self.lock:
            self.token='';self.cached=None;self.last_check=0;self.pair_code='';self.pair_token=''
            self._pair_generation+=1
        try:
            self.vault.clear()
        except CredentialStoreError as exc:
            raise MembershipError(str(exc)) from exc
        self.storage_error=''
        return {'ok':True,'serverDeviceRetained':self.protocol=='license-key'}
