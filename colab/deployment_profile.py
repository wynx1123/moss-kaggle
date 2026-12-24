"""Shared deployment-profile selection for Colab startup scripts.

The profile is intentionally resolved from environment variables so the same
source archive works for the local Colab CLI, the managed panel, and the
Cloudflare runtime bootstrap.  Model selections are manifest paths, which
keeps the dataset verifier's size and checksum checks in one place.
"""
from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping

PROFILES = frozenset({'hybrid', 'llm-only', 'image-lite', 'video', 'on-demand'})
DEFAULT_PROFILE = 'hybrid'

# These are the models needed by the built-in image workflow before optional
# presentation assets such as the Anime LoRA and RealESRGAN are added.
IMAGE_LITE_PATHS = (
    'diffusion_models/Moss-大师pornmasterMoss_v1_int8_convrot.safetensors',
    'text_encoders/qwen3.5_9b_int8_convrot.safetensors',
    'vae/flux2-vae_small.safetensors',
    'loras/MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors',
)

IMAGE_LITE_HUGGINGFACE_PATHS = (
    'diffusion_models/moss_image_sft_int8_convrot.safetensors',
    'text_encoders/qwen3.5_9b_int8_convrot.safetensors',
    'vae/flux2-vae_small.safetensors',
    'loras/MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors',
)


def deployment_profile(environ: Mapping[str, str] | None = None) -> str:
    """Return and validate the selected deployment profile."""
    values = environ if environ is not None else os.environ
    profile = str(values.get('KOMA_DEPLOY_PROFILE', DEFAULT_PROFILE) or DEFAULT_PROFILE).strip().lower()
    if profile not in PROFILES:
        choices = ', '.join(sorted(PROFILES))
        raise ValueError(f'KOMA_DEPLOY_PROFILE must be one of: {choices}')
    return profile


def _model_list_value(raw: str) -> list[str]:
    raw = raw.strip()
    if not raw:
        return []
    if raw.startswith('['):
        value = json.loads(raw)
        if not isinstance(value, list):
            raise ValueError('KOMA_DEPLOY_MODELS JSON value must be an array')
        items = value
    else:
        items = raw.replace('\n', ',').split(',')
    result = []
    for item in items:
        if not isinstance(item, str) or not item.strip():
            raise ValueError('KOMA_DEPLOY_MODELS must contain non-empty paths')
        path = item.strip().replace('\\', '/')
        if path.startswith('/') or '..' in path.split('/') or ':' in path:
            raise ValueError('KOMA_DEPLOY_MODELS contains an unsafe path')
        if path not in result:
            result.append(path)
    return result


def requested_model_paths(environ: Mapping[str, str] | None = None) -> list[str]:
    """Read an optional comma-separated or JSON model-path allowlist."""
    values = environ if environ is not None else os.environ
    return _model_list_value(str(values.get('KOMA_DEPLOY_MODELS', '') or ''))


def selected_manifest_entries(
    manifest: Iterable[Mapping[str, object]],
    profile: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> list[Mapping[str, object]]:
    """Select the manifest entries required by a deployment profile.

    ``llm-only``, ``video``, and ``on-demand`` deliberately select no default
    image package so users can boot quickly and choose templates on demand.
    ``image-lite`` uses the four core image entries unless an explicit list is
    supplied.  Explicit paths must exist in the manifest to avoid silently
    producing a partially verified runtime.
    """
    values = environ if environ is not None else os.environ
    selected_profile = profile or deployment_profile(values)
    if selected_profile not in PROFILES:
        raise ValueError(f'Unknown deployment profile: {selected_profile}')
    entries = list(manifest)
    by_path = {str(entry.get('path')): entry for entry in entries}
    explicit = requested_model_paths(values)
    if explicit:
        unknown = [path for path in explicit if path not in by_path]
        if unknown:
            raise ValueError('KOMA_DEPLOY_MODELS contains unknown manifest path(s): ' + ', '.join(unknown))
        paths = set(explicit)
    elif selected_profile == 'hybrid':
        paths = set(by_path)
    elif selected_profile == 'image-lite':
        paths = set(IMAGE_LITE_HUGGINGFACE_PATHS if
                    str(values.get('KOMA_MODEL_SOURCE', '')).strip().lower() == 'huggingface'
                    else IMAGE_LITE_PATHS)
    else:
        paths = set()
    unknown_defaults = paths.difference(by_path)
    if unknown_defaults:
        raise ValueError('Deployment profile refers to missing manifest path(s): ' + ', '.join(sorted(unknown_defaults)))
    return [entry for entry in entries if str(entry.get('path')) in paths]


def optional_service_assets(profile: str, environ: Mapping[str, str] | None = None) -> frozenset[str]:
    """Return optional downloads enabled for the selected image service."""
    values = environ if environ is not None else os.environ
    raw = str(values.get('KOMA_DEPLOY_ASSETS', '') or '').strip()
    if raw:
        requested = {item.strip().lower() for item in raw.replace('\n', ',').split(',') if item.strip()}
        unknown = requested.difference({'anime-lora', 'upscale'})
        if unknown:
            raise ValueError('KOMA_DEPLOY_ASSETS contains unknown asset(s): ' + ', '.join(sorted(unknown)))
        return frozenset(requested)
    return frozenset({'anime-lora', 'upscale'}) if profile == 'hybrid' else frozenset()
