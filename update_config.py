"""Public release-verification configuration for official Kareless builds.
Never embed the matching private publisher key in desktop releases.
"""
UPDATE_PUBLIC_KEY_HEX = "785c87c881b1399da06cde0c1399e2b96f58056873623e95724fff2c7daee3fc"
# Permanent denylist: replacing UPDATE_PUBLIC_KEY_HEX must not restore trust in
# this previously exposed key. This public value is not replacement key material.
REVOKED_UPDATE_PUBLIC_KEYS = frozenset({
    "b87f5f79ade4c306906282f0aed799c99445c026331fc766210a7ce8cfd0eb14",
})
DEFAULT_UPDATE_FEED = "https://kurlus.app/api/releases/stable"
PUBLIC_RELEASE_ORIGIN = "https://kurlus.app"
