#!/usr/bin/env python3
"""Detachment is disabled until independent APFS hierarchy checks are available."""


def detach():
    raise RuntimeError(
        'detach disabled: independent APFS hierarchy and post-detach confirmation '
        'are unavailable; retain all artifacts'
    )


if __name__ == '__main__':
    detach()
