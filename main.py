#!/usr/bin/env python3
"""Compatibility entry point; share training and runtime with wheel_light/main.py."""
from wheel_light.app import main, build_controller, start_real_inputs, _make_detectors


if __name__ == "__main__":
    raise SystemExit(main())
