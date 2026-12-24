"""Notebook channel identities shared by runtime bootstrap and panel validation."""
from __future__ import annotations

import json
from pathlib import Path

CHANNELS = json.loads((Path(__file__).resolve().parent / 'notebooks/channels.json').read_text(encoding='utf-8'))
NOTEBOOK_PROVIDERS = frozenset(channel['provider'] for channel in CHANNELS)


def channel_for(provider: str, instance_type: str | None = None) -> dict:
    instance_type = instance_type or 'gpu'
    for channel in CHANNELS:
        if channel['provider'] == provider and channel['instance_type'] == instance_type:
            return dict(channel)
    raise ValueError('Notebook 渠道或实例类型无效')
