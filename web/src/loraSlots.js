/**
 * Multi-LoRA independent slot merging & payload normalization helpers.
 */

export function mergeWorkflowLoraSlots(discoveredSlots = [], previousSlots = []) {
  const prevByNode = new Map();
  for (const item of previousSlots) {
    if (item?.node_id) prevByNode.set(String(item.node_id), item);
  }
  const merged = discoveredSlots.map((slot) => {
    const prev = prevByNode.get(String(slot.node_id));
    if (prev && prev.lora_name === slot.lora_name) {
      return {
        ...slot,
        enabled: prev.enabled !== false,
        strength_model: Number.isFinite(Number(prev.strength_model)) ? Number(prev.strength_model) : slot.strength_model,
        strength_clip: slot.strength_clip === null
          ? null
          : (Number.isFinite(Number(prev.strength_clip)) ? Number(prev.strength_clip) : slot.strength_clip),
      };
    }
    return { ...slot, enabled: true };
  });
  // Preserve extra user-appended dynamic tail LoRAs (those without node_id)
  const extras = previousSlots.filter((item) => !item?.node_id);
  return [...merged, ...extras];
}

export function buildLoraOverridesPayload(slots = []) {
  const out = [];
  for (const slot of slots) {
    if (!slot || typeof slot !== 'object') continue;
    const name = String(slot.lora_name || '').trim().replaceAll('\\', '/');
    const isWorkflowSlot = Boolean(slot.node_id);
    if (!isWorkflowSlot && (!name || !slot.enabled)) continue;
    const sm = Math.max(-4, Math.min(4, Number(slot.strength_model ?? 1.0) || 0));
    const entry = {
      ...(isWorkflowSlot ? { node_id: String(slot.node_id) } : {}),
      lora_name: name,
      strength_model: sm,
      enabled: slot.enabled !== false,
    };
    if (slot.strength_clip !== null && slot.strength_clip !== undefined && slot.strength_clip !== '') {
      entry.strength_clip = Math.max(-4, Math.min(4, Number(slot.strength_clip) || 0));
    }
    out.push(entry);
  }
  return out;
}
