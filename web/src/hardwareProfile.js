/**
 * Hardware capability analysis & model compatibility recommender.
 * Works both with detailed gateway probe metrics (compute capability, CPU cores,
 * RAM free, precision flags) and falls back cleanly by inferring GPU architecture
 * from gpu_name / provider for older running gateways.
 */

export const HARDWARE_PRESETS = [
  {
    id: 't4-16g',
    label: '15G 免费 T4',
    shortLabel: 'Colab T4 (15G / 12.7G 内存)',
    gpuName: 'Tesla T4',
    gpuArch: 'Turing (sm_75)',
    gpuBackend: 'cuda',
    vramGb: 15,
    ramGb: 12.7,
    diskFreeGb: 75,
    provider: 'colab',
    fp16Supported: true,
    int8Supported: true,
    bf16Supported: false,
    fp8Supported: false,
  },
  {
    id: 'l4-24g',
    label: '24G L4 / 4090',
    shortLabel: '24G 显存 (L4 / RTX 4090)',
    gpuName: 'NVIDIA L4 / RTX 4090',
    gpuArch: 'Ada Lovelace (sm_89)',
    gpuBackend: 'cuda',
    vramGb: 24,
    ramGb: 32,
    diskFreeGb: 120,
    provider: 'colab',
    fp16Supported: true,
    int8Supported: true,
    bf16Supported: true,
    fp8Supported: true,
  },
  {
    id: 'amd-48g',
    label: '48G AMD / A100',
    shortLabel: '48G 旗舰卡 (AMD W7900 / A100)',
    gpuName: 'AMD Radeon PRO W7900 (48G)',
    gpuArch: 'RDNA 3 (gfx1100)',
    gpuBackend: 'rocm',
    vramGb: 48,
    ramGb: 64,
    diskFreeGb: 200,
    provider: 'amd',
    fp16Supported: true,
    int8Supported: true,
    bf16Supported: true,
    fp8Supported: false,
  },
  {
    id: 'local-8g',
    label: '8–12G 本机',
    shortLabel: '8–12G 轻量显卡 / 本机',
    gpuName: '8–12 GB 桌面显卡',
    gpuArch: 'CUDA / Metal',
    gpuBackend: 'cuda',
    vramGb: 10,
    ramGb: 16,
    diskFreeGb: 80,
    provider: 'local',
    fp16Supported: true,
    int8Supported: true,
    bf16Supported: true,
    fp8Supported: false,
  },
];

function num(value) {
  if (value == null || value === '' || typeof value === 'boolean') return null;
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

export function inferGpuSpecsFromName(gpuName = '', provider = '') {
  const raw = String(gpuName || '').trim();
  const low = raw.toLowerCase();
  if (/\bt4\b/.test(low)) {
    return {
      shortName: 'Tesla T4',
      gpuArch: 'Turing (sm_75)',
      gpuBackend: 'cuda',
      fp16Supported: true,
      int8Supported: true,
      bf16Supported: false,
      fp8Supported: false,
    };
  }
  if (/\bp100\b/.test(low)) {
    return {
      shortName: 'Tesla P100',
      gpuArch: 'Pascal (sm_60)',
      gpuBackend: 'cuda',
      fp16Supported: true,
      int8Supported: false,
      bf16Supported: false,
      fp8Supported: false,
    };
  }
  if (/\bv100\b/.test(low)) {
    return {
      shortName: 'Tesla V100',
      gpuArch: 'Volta (sm_70)',
      gpuBackend: 'cuda',
      fp16Supported: true,
      int8Supported: false,
      bf16Supported: false,
      fp8Supported: false,
    };
  }
  if (/\bl4\b|\b4090\b|\b4080\b|\b4070\b|\b4060\b|\bada\b/.test(low)) {
    return {
      shortName: raw.replace(/^cuda:\d+\s*/i, '').replace(/\s*:\s*cudaMallocAsync$/i, '') || 'NVIDIA Ada GPU',
      gpuArch: 'Ada Lovelace (sm_89)',
      gpuBackend: 'cuda',
      fp16Supported: true,
      int8Supported: true,
      bf16Supported: true,
      fp8Supported: true,
    };
  }
  if (/\bh100\b|\bh200\b/.test(low)) {
    return {
      shortName: raw.replace(/^cuda:\d+\s*/i, '').replace(/\s*:\s*cudaMallocAsync$/i, ''),
      gpuArch: 'Hopper (sm_90)',
      gpuBackend: 'cuda',
      fp16Supported: true,
      int8Supported: true,
      bf16Supported: true,
      fp8Supported: true,
    };
  }
  if (/\ba100\b|\ba10g\b|\b3090\b|\b3080\b|\b3060\b|\ba6000\b/.test(low)) {
    return {
      shortName: raw.replace(/^cuda:\d+\s*/i, '').replace(/\s*:\s*cudaMallocAsync$/i, ''),
      gpuArch: 'Ampere (sm_80/86)',
      gpuBackend: 'cuda',
      fp16Supported: true,
      int8Supported: true,
      bf16Supported: true,
      fp8Supported: false,
    };
  }
  if (/\bw7900\b|\bgfx1100\b|\b7900\b|\bradeon\b|\bamd\b/.test(low) || provider === 'amd') {
    return {
      shortName: raw || 'AMD ROCm GPU',
      gpuArch: 'RDNA 3 (gfx1100)',
      gpuBackend: 'rocm',
      fp16Supported: true,
      int8Supported: true,
      bf16Supported: true,
      fp8Supported: false,
    };
  }
  if (low === 'cpu') {
    return {
      shortName: 'CPU',
      gpuArch: 'CPU 推理',
      gpuBackend: 'cpu',
      fp16Supported: false,
      int8Supported: true,
      bf16Supported: false,
      fp8Supported: false,
    };
  }
  const cleanName = raw.replace(/^cuda:\d+\s*/i, '').replace(/\s*:\s*cudaMallocAsync$/i, '').trim();
  return {
    shortName: cleanName || '',
    gpuArch: '',
    gpuBackend: provider === 'amd' ? 'rocm' : cleanName ? 'cuda' : '',
    fp16Supported: Boolean(cleanName),
    int8Supported: Boolean(cleanName),
    bf16Supported: null,
    fp8Supported: null,
  };
}

export function cleanGpuName(gpuName = '') {
  return String(gpuName || '')
    .replace(/^cuda:\d+\s*/i, '')
    .replace(/\s*:\s*cudaMallocAsync$/i, '')
    .trim();
}

export function regionInfoForProvider(provider = '', healthRegion = '', healthSource = '') {
  const region = healthRegion || (['colab', 'kaggle'].includes(provider) ? 'overseas' : ['amd', 'modelscope'].includes(provider) ? 'domestic' : provider === 'local' ? 'local' : 'unknown');
  const source = healthSource || (region === 'overseas' ? 'huggingface' : 'hf-mirror');
  if (region === 'overseas') {
    return { region, source, label: '海外机房', sourceLabel: '直连 HuggingFace（高速）' };
  }
  if (region === 'domestic') {
    return { region, source, label: '国内机房', sourceLabel: 'HF-Mirror 镜像加速' };
  }
  if (region === 'local') {
    return { region, source, label: '本机环境', sourceLabel: '优先 HF-Mirror 镜像' };
  }
  return { region: 'unknown', source, label: '外部节点', sourceLabel: '自动选择下载源' };
}

export function buildHardwareFromNode(node) {
  if (!node) return null;
  const h = node.health || {};
  const provider = node.provider || '';
  const rawGpu = h.gpu_name || '';
  const inferred = inferGpuSpecsFromName(rawGpu, provider);
  const vramGb = num(h.vram_total_gb) ?? num(h.vram_gb) ?? num(node.vram_gb) ?? 0;
  const vramUsedGb = num(h.vram_used_gb);
  const vramFreeGb = num(h.vram_free_gb) ?? (vramUsedGb != null && vramGb > 0 ? Math.max(0, vramGb - vramUsedGb) : null);
  const ramGb = num(h.ram_total_gb);
  const ramUsedGb = num(h.ram_used_gb);
  const ramFreeGb = num(h.ram_free_gb) ?? (ramUsedGb != null && ramGb != null ? Math.max(0, ramGb - ramUsedGb) : null);
  const diskTotalGb = num(h.disk_total_gb);
  const diskFreeGb = num(h.disk_free_gb);
  const cpuCores = num(h.cpu_cores);
  const gpuArch = h.gpu_arch || inferred.gpuArch;
  const gpuBackend = h.gpu_backend || inferred.gpuBackend;
  const fp16Supported = typeof h.fp16_supported === 'boolean' ? h.fp16_supported : inferred.fp16Supported;
  const int8Supported = typeof h.int8_supported === 'boolean' ? h.int8_supported : inferred.int8Supported;
  const bf16Supported = typeof h.bf16_supported === 'boolean' ? h.bf16_supported : inferred.bf16Supported;
  const fp8Supported = typeof h.fp8_supported === 'boolean' ? h.fp8_supported : inferred.fp8Supported;
  const regionInfo = regionInfoForProvider(provider, h.region, h.recommended_source);

  return {
    id: node.id || 'primary',
    name: node.name || '当前节点',
    online: Boolean(h.online),
    provider,
    gpuName: cleanGpuName(rawGpu) || inferred.shortName || (vramGb > 0 ? `${vramGb.toFixed(0)} GB GPU` : ''),
    gpuArch,
    computeCapability: h.compute_capability || '',
    gpuBackend,
    driverVersion: h.driver_version || '',
    pytorchVersion: h.pytorch_version || '',
    cpuCores,
    cpuModel: h.cpu_model || '',
    vramGb,
    vramUsedGb,
    vramFreeGb,
    ramGb,
    ramUsedGb,
    ramFreeGb,
    diskTotalGb,
    diskFreeGb,
    fp16Supported,
    int8Supported,
    bf16Supported,
    fp8Supported,
    region: regionInfo.region,
    regionLabel: regionInfo.label,
    recommendedSource: regionInfo.source,
    sourceLabel: regionInfo.sourceLabel,
  };
}

export function analyzeNodeHardware(node) {
  const hw = buildHardwareFromNode(node);
  if (!hw) return null;

  let tierId = 'local-8g';
  let tierLabel = '待探测算力等级';
  if (hw.vramGb >= 40) {
    tierId = 'amd-48g';
    tierLabel = '旗舰大显存档（40–48 GB+）';
  } else if (hw.vramGb >= 20) {
    tierId = 'l4-24g';
    tierLabel = '中端大显存档（24 GB）';
  } else if (hw.vramGb >= 13) {
    tierId = 't4-16g';
    tierLabel = '主流免费 GPU 档（15–16 GB）';
  } else if (hw.vramGb >= 6) {
    tierId = 'local-8g';
    tierLabel = '轻量 GPU 档（8–12 GB）';
  } else if (hw.online) {
    tierId = 'local-8g';
    tierLabel = 'CPU / 极轻量模式';
  }

  const precisions = [
    { name: 'FP16', supported: hw.fp16Supported },
    { name: 'INT8', supported: hw.int8Supported },
    { name: 'BF16', supported: hw.bf16Supported },
    { name: 'FP8', supported: hw.fp8Supported },
  ].filter(item => item.supported !== null);

  const warnings = [];
  if (hw.ramGb != null && hw.ramGb > 0 && hw.ramGb < 16) {
    warnings.push(
      `系统内存仅 ${hw.ramGb.toFixed(1)} GB：容易在加载大文件时爆内存，优先选 6–10 GB 生图模型或 9B 以下 Q4 对话模型。`,
    );
  }
  if (hw.diskFreeGb != null && hw.diskFreeGb < 25) {
    warnings.push(`剩余磁盘仅 ${hw.diskFreeGb.toFixed(1)} GB：下载大型模型前请先清理不需要的缓存。`);
  }
  if (hw.bf16Supported === false && hw.vramGb > 0) {
    warnings.push(`${hw.gpuName || '当前显卡'} 不支持原生 BF16 / FP8：选 FP16 或 GGUF Q4 量化速度更稳。`);
  }

  let recommendedImage = [];
  let recommendedLlm = [];
  let summaryLine = '点击「立即探测」获取完整显卡与内存规格后，会自动给出推荐模型。';

  if (hw.vramGb >= 40) {
    recommendedImage = ['MOSS-Image INT8 (8步)', 'FLUX.1-dev Q4', 'Illustrious-XL v2.0'];
    recommendedLlm = ['千问4 35B-A3B', '千问3 Next 80B', '千问3.5 27B'];
    summaryLine = '大显存旗舰机：生图全系、千问 4 35B / 千问 3 Next 80B / 千问 3.5 27B 与视频生成都能流畅满速运行。';
  } else if (hw.vramGb >= 20) {
    recommendedImage = ['MOSS-Image INT8 (8步)', 'FLUX.1-dev Q4', 'Illustrious-XL v2.0'];
    recommendedLlm = ['千问3.5 27B 多模态', '千问3.5 35B-A3B', '千问3.5 9B'];
    summaryLine = '24G 黄金配置：MOSS 生图、FLUX 写实、二次元 XL，以及千问 3.5 27B / 35B-A3B 多模态对话都能直接跑。';
  } else if (hw.vramGb >= 13) {
    recommendedImage = ['Illustrious-XL v2.0 (6.5G)', 'NoobAI-XL v1.1 (6.6G)', 'FLUX.1-schnell Q4 (9.6G)'];
    recommendedLlm = ['千问3.5 9B 多模态 (6.4G)', '千问3.5 4B 极速 (3.3G)'];
    summaryLine = hw.ramGb != null && hw.ramGb < 16
      ? '适合：Illustrious-XL / NoobAI-XL / FLUX Q4 生图，以及千问 3.5 9B / 4B 对话（因内存 12.7G 偏小，慎用 >15 GB 大包）。'
      : '适合：Illustrious-XL / NoobAI-XL / FLUX Q4 生图，以及千问 3.5 9B / 4B 多模态对话。';
  } else if (hw.vramGb >= 6) {
    recommendedImage = ['Illustrious-XL v2.0 (6.5G)', 'NoobAI-XL v1.1 (6.6G)'];
    recommendedLlm = ['千问3.5 4B 极速 (3.3G)'];
    summaryLine = '轻量显卡配置：优先用 Illustrious-XL / NoobAI-XL 单文件生图，以及千问 3.5 4B 轻量多模态对话。';
  }

  return {
    ...hw,
    tierId,
    tierLabel,
    precisions,
    warnings,
    recommendedImage,
    recommendedLlm,
    summaryLine,
  };
}

/**
 * Evaluate whether a catalog item (image / llm / video) fits a hardware profile.
 * `hardware` may be null (meaning "no hardware filter / unknown").
 */
export function evaluateTemplateFit(entry, hardware) {
  if (!hardware || !hardware.vramGb) {
    return { level: 'unknown', badge: '', reason: '', score: 1 };
  }

  const reqVram = Number(entry?.recommendedVramGb ?? entry?.template?.recommended_vram_gb ?? entry?.imageTemplate?.recommended_vram_gb ?? 0);
  const reqRam = Number(entry?.recommendedRamGb ?? entry?.template?.recommended_ram_gb ?? entry?.imageTemplate?.recommended_ram_gb ?? 0);
  const bytes = Number(entry?.totalBytes || 0);
  const sizeGb = bytes > 0 ? bytes / (1024 ** 3) : 0;

  const vram = Number(hardware.vramGb || 0);
  const ram = hardware.ramGb != null ? Number(hardware.ramGb) : null;
  const diskFree = hardware.diskFreeGb != null ? Number(hardware.diskFreeGb) : null;

  if (reqVram > 0 && vram + 1 < reqVram) {
    return {
      level: 'incompatible',
      badge: '显存不足',
      reason: `需要约 ${reqVram} GB 显存，当前机器仅 ${vram.toFixed(0)} GB 显存，不建议部署。`,
      score: 0,
    };
  }

  if (diskFree != null && sizeGb > 0 && diskFree < sizeGb * 1.15) {
    return {
      level: 'caution',
      badge: '磁盘偏紧',
      reason: `权重约 ${sizeGb.toFixed(1)} GB，当前剩余磁盘 ${diskFree.toFixed(1)} GB，请先确认磁盘空间。`,
      score: 1,
    };
  }

  if (ram != null && reqRam > 0 && ram + 0.5 < reqRam) {
    if (ram < reqRam * 0.72) {
      return {
        level: 'incompatible',
        badge: '内存不足',
        reason: `建议 ${reqRam} GB 系统内存，当前仅 ${ram.toFixed(1)} GB，加载权重极易崩溃。`,
        score: 0,
      };
    }
    return {
      level: 'caution',
      badge: '内存偏紧',
      reason: `建议 ${reqRam} GB 内存，当前机器为 ${ram.toFixed(1)} GB，加载时可能较慢或触发 OOM，建议优先选更轻量的预设。`,
      score: 1,
    };
  }

  // Extra margin check when VRAM is slightly below recommended (within 1 GB tolerance)
  if (reqVram > 0 && vram < reqVram) {
    return {
      level: 'caution',
      badge: '勉强可跑',
      reason: `建议 ${reqVram} GB 显存，当前为 ${vram.toFixed(1)} GB，可运行但建议适当降低分辨率或上下文长度。`,
      score: 2,
    };
  }

  return {
    level: 'recommended',
    badge: '本机推荐',
    reason: `完全匹配当前 ${hardware.gpuName || `${vram.toFixed(0)}G GPU`}${ram ? `（${ram.toFixed(1)}G 内存）` : ''}，可流畅运行。`,
    score: 3,
  };
}
