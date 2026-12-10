const SUPPORTED_MODEL_EXTENSION = /\.(?:safetensors|pt|pth|bin|onnx)$/i;

function workflowFields(source) {
  if (Array.isArray(source.fields)) {
    return source.fields.map((field) => ({ ...field }));
  }

  return (source.groups || []).flatMap((group) => (group.fields || []).map((field) => ({
    ...field,
    group: field.group || group.title,
    class_type: field.class_type || group.class_type,
  })));
}

function encodeRepo(repo) {
  const value = String(repo || '');
  if (typeof globalThis.btoa === 'function') {
    return globalThis.btoa(value).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/g, '');
  }
  return Array.from(value).map((character) => character.charCodeAt(0).toString(16).padStart(2, '0')).join('');
}

export function getBaseModelFields(data = {}) {
  const source = data.form || data;
  const values = source.overrides || source.values || {};
  const locked = new Set(source.locked || []);

  return workflowFields(source).flatMap((field) => {
    const key = field.key || field.id;
    const input = field.input || String(key || '').split('.').at(-1);
    const classType = field.class_type || field.classType || field.node_type || '';
    let loaderKind = '';

    if (input === 'unet_name' && (!classType || /UNETLoader/i.test(classType))) {
      loaderKind = 'unet';
    } else if (input === 'ckpt_name' && (!classType || /CheckpointLoader/i.test(classType))) {
      loaderKind = 'checkpoint';
    }

    if (!loaderKind || !key) return [];

    return [{
      key,
      nodeId: String(field.node_id || String(key).split('.')[0]),
      input,
      classType: classType || (loaderKind === 'unet' ? 'UNETLoader' : 'CheckpointLoader'),
      label: field.label || field.group || classType || loaderKind,
      loaderKind,
      options: Array.isArray(field.options) ? field.options.filter((option) => typeof option === 'string') : [],
      value: values[key] ?? field.value ?? '',
      locked: field.locked === true || locked.has(key),
    }];
  });
}

export function supportsBaseModelFile(filename) {
  return SUPPORTED_MODEL_EXTENSION.test(String(filename || ''));
}

export function buildBaseModelCacheTarget(entry, field) {
  const filename = String(entry.filename || entry.name || '');
  const repoPrefix = entry.repo ? `hf-${encodeRepo(entry.repo)}` : '';
  const modelName = repoPrefix ? `${repoPrefix}/${filename}` : filename;
  const folder = field.loaderKind === 'checkpoint' ? 'checkpoints' : 'diffusion_models';

  return {
    filename,
    modelName,
    name: modelName,
    target: `${folder}/${modelName}`,
  };
}

export function findBaseModelOption(field, target) {
  const options = field?.options || [];
  const exact = [target.modelName, target.filename].find((candidate) => options.includes(candidate));
  return exact === target.modelName ? exact : '';
}
