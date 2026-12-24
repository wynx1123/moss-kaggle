"""Prevent a cleanup node from copying more GPU weights to RAM than can fit."""
from __future__ import annotations

import logging
from pathlib import Path
import re

GIB = 1024 ** 3
LOG = logging.getLogger("koma.cleanup")


def available_ram_bytes():
    """Use the tighter of physical availability and readable cgroup limits."""
    try:
        meminfo = dict(re.findall(r"^(\w+):\s+(\d+)\s+kB", Path("/proc/meminfo").read_text(), re.M))
        available = int(meminfo["MemAvailable"]) * 1024
    except (OSError, KeyError, ValueError):
        try:
            import psutil
            available = psutil.virtual_memory().available
        except (ImportError, OSError):
            return 0
    roots = [Path("/sys/fs/cgroup")]
    try:
        for line in Path("/proc/self/cgroup").read_text().splitlines():
            group = line.split(":", 2)[-1].lstrip("/")
            root = Path("/sys/fs/cgroup") / group
            if root.is_relative_to(Path("/sys/fs/cgroup")):
                roots.extend([root, *root.parents])
    except OSError:
        pass
    for root in set(roots):
        for maximum, current in [("memory.max", "memory.current"), ("memory/memory.limit_in_bytes", "memory/memory.usage_in_bytes")]:
            try:
                limit = int((root / maximum).read_text().strip())
                used = int((root / current).read_text().strip())
                available = min(available, max(0, limit - used))
            except (OSError, ValueError):
                pass
    return available


def unload_models_if_ram_allows(manager, *, available=None):
    """Retain GPU models when force-offloading would exhaust system memory.

    Normal ComfyUI model loading and smart-memory decisions remain unchanged.
    The caller still clears its own cache and CUDA allocator's unused blocks.
    """
    available = available_ram_bytes() if available is None else available
    try:
        resident = sum(max(0, int(model.model_loaded_memory())) for model in manager.current_loaded_models
                       if model.model is not None and getattr(model.device, "type", "cuda") != "cpu")
    except (AttributeError, TypeError, ValueError):
        LOG.warning("MOSS cleanup retained model cache: offload memory could not be measured")
        return False
    # CPU copies, restored LoRA weights and temporary transfer buffers may
    # coexist with existing CPU tensors; leave room beyond resident GPU bytes.
    required = int(resident * 1.2) + 2 * GIB
    if available < required:
        LOG.info("MOSS cleanup retained GPU model cache: %.2f GiB RAM available, %.2f GiB needed for forced offload",
                 available / GIB, required / GIB)
        return False
    manager.unload_all_models()
    return True


def apply_easy_cleanup_guard(comfy_root):
    """Patch only Easy-Use's cleanup helper, preserving node schema and output."""
    root = Path(comfy_root)
    changed = []
    for repository in (root / "custom_nodes").glob("*"):
        source = repository / "py/libs/utils.py"
        if not source.is_file():
            continue
        text = source.read_text(encoding="utf-8")
        start = text.find("def cleanGPUUsedForce():")
        if start < 0:
            continue
        stop = text.find("\ndef ", start + 1)
        stop = len(text) if stop < 0 else stop
        helper = text[start:stop]
        if "unload_models_if_ram_allows" in helper:
            continue
        target = "    mm.unload_all_models()"
        if helper.count(target) != 1:
            raise RuntimeError("Easy-Use cleanup source changed; cannot apply RAM guard")
        backup = source.with_name(source.name + ".koma-original")
        if not backup.exists():
            backup.write_bytes(source.read_bytes())
        helper = helper.replace(target, "    from koma_cleanup_guard import unload_models_if_ram_allows\n    unload_models_if_ram_allows(mm)")
        source.write_text(text[:start] + helper + text[stop:], encoding="utf-8")
        changed.append(repository.name)
    return changed
