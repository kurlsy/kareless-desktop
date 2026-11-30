"""OS-backed desktop membership token storage.

The token is never written to a Kareless JSON file. Windows uses Credential
Manager/DPAPI via keyring; macOS uses Keychain. Linux/source-only environments
without a verified native backend deliberately cannot persist a paid token.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import os
from pathlib import Path
import sys


class CredentialStoreError(RuntimeError):
    pass


class SecureCredentialStore:
    SERVICE = 'Kareless desktop membership'

    def __init__(self, data_dir, origin='', *, backend=None, platform=None):
        self.legacy_path = Path(data_dir) / 'desktop-membership.json'
        identity = f'{Path(data_dir).expanduser().resolve()}\0{origin.rstrip("/")}'.encode('utf8')
        self.account = 'desktop-' + hashlib.sha256(identity).hexdigest()
        self.platform = platform if platform is not None else sys.platform
        self.backend = backend

    def _vault(self):
        if self.backend is not None:
            return self.backend
        if self.platform not in ('win32', 'darwin'):
            raise CredentialStoreError('A supported Windows Credential Manager or macOS Keychain is required')
        try:
            keyring = importlib.import_module('keyring')
            backend = keyring.get_keyring()
            module = type(backend).__module__
            # Never accept Null, plaintext, third-party or development backends
            # for a commercial bearer token.
            allowed = ('keyring.backends.Windows',) if self.platform == 'win32' else ('keyring.backends.macOS',)
            if not any(module.startswith(name) for name in allowed):
                raise CredentialStoreError('No trusted operating-system credential vault is available')
            return keyring
        except ImportError as exc:
            raise CredentialStoreError('Secure credential storage is not installed') from exc

    def load(self):
        """Migrate older plaintext credentials only after vault persistence works."""
        try:
            vault = self._vault()
        except CredentialStoreError:
            # Never keep a legacy plaintext token on an unsupported host.
            self.legacy_path.unlink(missing_ok=True)
            raise
        try:
            existing = vault.get_password(self.SERVICE, self.account)
        except Exception as exc:
            raise CredentialStoreError('Could not unlock the system credential vault') from exc
        if isinstance(existing, str) and len(existing) >= 32:
            # Delete any leftover legacy token only after a successful vault read.
            self.legacy_path.unlink(missing_ok=True)
            return existing
        if self.legacy_path.exists():
            try:
                obj = json.loads(self.legacy_path.read_text(encoding='utf8'))
                old_token = obj.get('token') if isinstance(obj, dict) else None
                if isinstance(old_token, str) and len(old_token) >= 32:
                    self.store(old_token)
                    return old_token
            except (OSError, ValueError, TypeError):
                pass
            finally:
                # Old file must never remain a usable commercial credential.
                self.legacy_path.unlink(missing_ok=True)
        return None

    def store(self, token):
        if not isinstance(token, str) or len(token) < 32:
            raise CredentialStoreError('Invalid membership credential')
        try:
            self._vault().set_password(self.SERVICE, self.account, token)
        except CredentialStoreError:
            raise
        except Exception as exc:
            raise CredentialStoreError('Could not save your license securely in the operating system') from exc
        self.legacy_path.unlink(missing_ok=True)

    def clear(self):
        try:
            self._vault().delete_password(self.SERVICE, self.account)
        except CredentialStoreError:
            raise
        except Exception as exc:
            # Missing items are okay, vault transport/permission errors aren't.
            if exc.__class__.__name__ != 'PasswordDeleteError':
                raise CredentialStoreError('Could not clear your stored membership credential') from exc
        finally:
            self.legacy_path.unlink(missing_ok=True)
