/**
 * Builds ready-to-activate portable ComfyUI API workflows (`koma-workflow/v1`)
 * for each built-in image template so users can download a model and generate
 * immediately without manually editing JSON graphs or fighting MOSS defaults.
 */

function basename(path) {
  return String(path || '').split('/').pop() || '';
}

export function buildImageTemplateWorkflow(imageTemplate) {
  if (!imageTemplate || !imageTemplate.id) return null;
  if (imageTemplate.id === 'moss-image-int8') {
    return {
      builtin: true,
      name: '',
      steps: Number(imageTemplate.steps) || 8,
      cfg_scale: Number(imageTemplate.cfg) || 1,
      workflow: null,
    };
  }

  const files = Array.isArray(imageTemplate.files) ? imageTemplate.files : [];
  const ckptFile = files.find(f => String(f.filename || '').startsWith('checkpoints/'));
  if (ckptFile) {
    const ckptName = basename(ckptFile.filename);
    const workflowName = `预设_${imageTemplate.id}`;
    return {
      builtin: false,
      name: workflowName,
      steps: Number(imageTemplate.steps) || 24,
      cfg_scale: Number(imageTemplate.cfg) || 6.5,
      workflow: {
        format: 'koma-workflow/v1',
        workflow: {
          '1': { class_type: 'CheckpointLoaderSimple', inputs: { ckpt_name: ckptName } },
          '2': { class_type: 'CLIPSetLastLayer', inputs: { clip: ['1', 1], stop_at_clip_layer: -2 } },
          '3': { class_type: 'CLIPTextEncode', inputs: { text: '%prompt%', clip: ['2', 0] } },
          '4': { class_type: 'CLIPTextEncode', inputs: { text: '%negative%', clip: ['2', 0] } },
          '5': { class_type: 'EmptyLatentImage', inputs: { width: '%width%', height: '%height%', batch_size: 1 } },
          '6': {
            class_type: 'KSampler',
            inputs: {
              seed: '%seed%',
              steps: '%steps%',
              cfg: '%cfg%',
              sampler_name: imageTemplate.sampler || 'euler_ancestral',
              scheduler: imageTemplate.scheduler || 'normal',
              denoise: 1,
              model: ['1', 0],
              positive: ['3', 0],
              negative: ['4', 0],
              latent_image: ['5', 0],
            },
          },
          '7': { class_type: 'VAEDecode', inputs: { samples: ['6', 0], vae: ['1', 2] } },
          '8': { class_type: 'SaveImage', inputs: { filename_prefix: 'koma_api', images: ['7', 0] } },
        },
        sources: {
          [ckptFile.filename]: ckptFile.url,
        },
      },
    };
  }

  const unetFile = files.find(f => String(f.filename || '').startsWith('unet/'));
  const t5File = files.find(f => String(f.filename || '').toLowerCase().includes('t5'));
  const clipLFile = files.find(f => String(f.filename || '').toLowerCase().includes('clip_l'));
  const vaeFile = files.find(f => String(f.filename || '').startsWith('vae/'));
  if (unetFile && t5File && clipLFile && vaeFile) {
    const workflowName = `预设_${imageTemplate.id}`;
    const isDev = imageTemplate.id.includes('dev');
    const sources = {};
    for (const f of files) {
      if (f.filename && f.url) sources[f.filename] = f.url;
    }
    const graph = {
      '1': { class_type: 'UnetLoaderGGUF', inputs: { unet_name: basename(unetFile.filename) } },
      '2': {
        class_type: 'DualCLIPLoaderGGUF',
        inputs: {
          clip_name1: basename(clipLFile.filename),
          clip_name2: basename(t5File.filename),
          type: 'flux',
        },
      },
      '3': { class_type: 'VAELoader', inputs: { vae_name: basename(vaeFile.filename) } },
      '4': { class_type: 'CLIPTextEncode', inputs: { text: '%prompt%', clip: ['2', 0] } },
      '5': { class_type: 'ConditioningZeroOut', inputs: { conditioning: ['4', 0] } },
      '6': { class_type: 'EmptySD3LatentImage', inputs: { width: '%width%', height: '%height%', batch_size: 1 } },
      '7': {
        class_type: 'KSampler',
        inputs: {
          seed: '%seed%',
          steps: '%steps%',
          cfg: 1,
          sampler_name: imageTemplate.sampler || 'euler',
          scheduler: imageTemplate.scheduler || 'simple',
          denoise: 1,
          model: ['1', 0],
          positive: isDev ? ['4b', 0] : ['4', 0],
          negative: ['5', 0],
          latent_image: ['6', 0],
        },
      },
      '8': { class_type: 'VAEDecode', inputs: { samples: ['7', 0], vae: ['3', 0] } },
      '9': { class_type: 'SaveImage', inputs: { filename_prefix: 'koma_api', images: ['8', 0] } },
    };
    if (isDev) {
      graph['4b'] = { class_type: 'FluxGuidance', inputs: { conditioning: ['4', 0], guidance: 3.5 } };
    }
    return {
      builtin: false,
      name: workflowName,
      steps: Number(imageTemplate.steps) || (isDev ? 20 : 4),
      cfg_scale: 1,
      workflow: {
        format: 'koma-workflow/v1',
        workflow: graph,
        sources,
      },
    };
  }

  return null;
}
