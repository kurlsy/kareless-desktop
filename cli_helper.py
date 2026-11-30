"""Separate CLI launcher for native builds; packages the upstream CLI intact."""
from pymobiledevice3.__main__ import main
if __name__=='__main__':
    raise SystemExit(main())
