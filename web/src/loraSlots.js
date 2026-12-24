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

export function buildStoryboardLoraPayload(slots = [], characterCard = null) {
  if (!characterCard) return buildLoraOverridesPayload(slots);
  const cardSlots = (characterCard.loras || []).map(lora => ({
    lora_name: lora.name, strength_model: lora.strength ?? 1,
    strength_clip: lora.strength ?? 1, enabled: true,
  }));
  return buildLoraOverridesPayload([...slots.filter(slot => !slot?.character_card_id), ...cardSlots]);
}

export function validateMediaLoras(value) {
  if (!Array.isArray(value) || value.length > 64) throw new Error('LoRA 数量无效');
  return value.map(item => {
    if (!item || typeof item !== 'object' || Array.isArray(item) || Object.keys(item).some(key => !['node_id','lora_name','strength_model','strength_clip','enabled'].includes(key))) throw new Error('LoRA 覆盖项无效');
    if (typeof (item.lora_name ?? '') !== 'string') throw new Error('LoRA 文件名无效');
    const name=(item.lora_name || '').trim().replaceAll('\\','/');
    if (name.length>260 || name.includes('\0') || name.startsWith('/') || /^[a-z]:/i.test(name) || name.split('/').includes('..')) throw new Error('LoRA 必须为受控相对文件名');
    if (item.node_id !== undefined && (typeof item.node_id !== 'string' || !/^[0-9A-Za-z_.-]{1,80}$/.test(item.node_id))) throw new Error('LoRA 节点无效');
    if (item.enabled !== undefined && typeof item.enabled !== 'boolean') throw new Error('LoRA 开关无效');
    for (const key of ['strength_model','strength_clip']) if (item[key] !== undefined && (typeof item[key] !== 'number' || !Number.isFinite(item[key]) || item[key]<-4 || item[key]>4)) throw new Error('LoRA 强度须为 -4 到 4');
    return {...item,lora_name:name};
  });
}
